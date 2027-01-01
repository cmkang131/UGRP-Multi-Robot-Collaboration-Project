#!/usr/bin/env python3
"""Persistent local Unix-domain-socket ACT inference daemon (zero reload latency, 100% lossless).

Loads `ColorAgnosticACTActor` (`solo-act-model-wide1-histmask-seg-step8000/actor`) once and serves
exact `predict_from_seg5(observation, seg5_frames)` over `/tmp/ugrp_act_daemon.sock` (mode 0600,
local-only, zero network exposure).

Usage:
  python act_daemon.py --socket /tmp/ugrp_act_daemon.sock
  python act_daemon.py --ping
  python act_daemon.py --stop
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import struct
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

KIT = Path(__file__).resolve().parent
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

ACT_DAEMON_SOCK_DEFAULT = '/tmp/ugrp_act_daemon.sock'
_HDR_FMT = '!I'
_HDR_SIZE = struct.calcsize(_HDR_FMT)


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise EOFError(f'socket closed after {len(buf)}/{n} bytes')
        buf.extend(chunk)
    return bytes(buf)


def _send_packet(conn: socket.socket, meta: dict[str, Any], raw_blobs: list[bytes] | None = None) -> None:
    meta_bytes = json.dumps(meta, separators=(',', ':')).encode('utf-8')
    parts = [struct.pack(_HDR_FMT, len(meta_bytes)), meta_bytes]
    if raw_blobs:
        for b in raw_blobs:
            parts.append(b)
    conn.sendall(b''.join(parts))


def _recv_packet(conn: socket.socket) -> tuple[dict[str, Any], bytes]:
    hdr = _recv_exact(conn, _HDR_SIZE)
    (meta_len,) = struct.unpack(_HDR_FMT, hdr)
    meta = json.loads(_recv_exact(conn, meta_len).decode('utf-8'))
    raw_len = int(meta.get('raw_bytes', 0))
    raw = _recv_exact(conn, raw_len) if raw_len > 0 else b''
    return meta, raw


class ACTDaemonClient:
    """Drop-in local Unix-socket client matching `ColorAgnosticACTActor`'s interface."""

    def __init__(self, socket_path: str | Path, *, model_path: str, load_s: float, timeout: float = 30.0):
        self.socket_path = str(socket_path)
        self.model_path = Path(model_path)
        self.load_s = round(float(load_s), 4)
        self.timeout = float(timeout)
        self.latencies_s: list[float] = []
        self.daemon_used: bool = True
        self._sock: socket.socket | None = None

    def _ensure_conn(self) -> socket.socket:
        if self._sock is None:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(self.timeout)
            s.connect(self.socket_path)
            self._sock = s
        return self._sock

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def predict_from_seg5(self, observation: dict[str, Any], seg5_frames: list[np.ndarray]) -> list[list[float]]:
        t0 = time.monotonic()
        blobs: list[bytes] = []
        shapes: list[list[int]] = []
        for arr in seg5_frames:
            a = np.ascontiguousarray(arr, dtype=np.uint8)
            shapes.append(list(a.shape))
            blobs.append(a.tobytes())
        req = {
            'cmd': 'predict',
            'obs': observation,
            'shapes': shapes,
            'raw_bytes': sum(len(b) for b in blobs),
        }
        for attempt in range(2):
            conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            conn.settimeout(self.timeout)
            try:
                conn.connect(self.socket_path)
                _send_packet(conn, req, blobs)
                resp, _ = _recv_packet(conn)
                if not resp.get('ok'):
                    raise RuntimeError(f'ACT daemon error: {resp.get("error")}')
                self.latencies_s.append(round(time.monotonic() - t0, 4))
                return resp['actions']
            except (OSError, EOFError):
                if attempt == 1:
                    raise
            finally:
                try:
                    conn.close()
                except OSError:
                    pass
        raise RuntimeError('ACT daemon request failed')


def ping_act_daemon(socket_path: str | Path = ACT_DAEMON_SOCK_DEFAULT, *, timeout: float = 2.0) -> dict[str, Any] | None:
    sock_p = str(socket_path)
    if not os.path.exists(sock_p):
        return None
    t0 = time.monotonic()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_p)
        _send_packet(s, {'cmd': 'ping', 'raw_bytes': 0})
        resp, _ = _recv_packet(s)
        if resp.get('ok'):
            resp['ping_s'] = round(time.monotonic() - t0, 4)
            return resp
        return None
    except (OSError, EOFError, ValueError):
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass


def stop_act_daemon(socket_path: str | Path = ACT_DAEMON_SOCK_DEFAULT, *, timeout: float = 3.0) -> bool:
    sock_p = str(socket_path)
    if not os.path.exists(sock_p):
        return True
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_p)
        _send_packet(s, {'cmd': 'shutdown', 'raw_bytes': 0})
        _recv_packet(s)
        return True
    except (OSError, EOFError, ValueError):
        return False
    finally:
        try:
            s.close()
        except OSError:
            pass


def connect_act_daemon(
    socket_path: str | Path = ACT_DAEMON_SOCK_DEFAULT,
    *,
    expected_model_path: str | Path | None = None,
    timeout: float = 30.0,
) -> ACTDaemonClient | None:
    """Connect to a live ACT daemon if healthy and serving expected_model_path; else return None."""
    t0 = time.monotonic()
    info = ping_act_daemon(socket_path, timeout=min(2.0, timeout))
    if not info:
        return None
    if expected_model_path is not None:
        if Path(info.get('model_path', '')).resolve() != Path(expected_model_path).resolve():
            return None
    return ACTDaemonClient(
        socket_path,
        model_path=str(info.get('model_path', expected_model_path or '')),
        load_s=time.monotonic() - t0,
        timeout=timeout,
    )


def serve_daemon(
    socket_path: str | Path = ACT_DAEMON_SOCK_DEFAULT,
    *,
    model_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    threads: int = 2,
    device: str = 'cpu',
) -> int:
    import act_3color_pick as act3

    resolved_model = Path(model_path or act3.MODEL_DEFAULT).resolve()
    resolved_repo = Path(repo_root or act3.REPO_ROOT_DEFAULT).resolve()
    sock_p = Path(socket_path)
    if sock_p.exists():
        sock_p.unlink()

    actor = act3.ColorAgnosticACTActor(resolved_model, repo_root=resolved_repo, threads=threads, device=device)
    print(
        f'[ACT_DAEMON] loaded {actor.model_path} in {actor.load_s:.3f}s (threads={threads}, device={device})',
        flush=True,
    )

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_p))
    os.chmod(str(sock_p), 0o600)
    srv.listen(8)
    srv.settimeout(0.5)

    stop_flag = {'stop': False}

    def _handle_sig(_signum, _frame):
        stop_flag['stop'] = True

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    print(f'[ACT_DAEMON] listening on {sock_p} (pid={os.getpid()})', flush=True)

    try:
        while not stop_flag['stop']:
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(30.0)
                try:
                    req, raw = _recv_packet(conn)
                except (EOFError, OSError):
                    continue
                cmd = req.get('cmd')
                if cmd == 'ping':
                    _send_packet(conn, {
                        'ok': True,
                        'model_path': str(actor.model_path),
                        'daemon_load_s': actor.load_s,
                        'pid': os.getpid(),
                    })
                elif cmd == 'shutdown':
                    stop_flag['stop'] = True
                    _send_packet(conn, {'ok': True, 'stopping': True})
                elif cmd == 'predict':
                    try:
                        frames: list[np.ndarray] = []
                        offset = 0
                        for shp in req['shapes']:
                            nbytes = int(np.prod(shp))
                            arr = np.frombuffer(raw, dtype=np.uint8, count=nbytes, offset=offset).reshape(shp)
                            frames.append(arr)
                            offset += nbytes
                        t0 = time.monotonic()
                        actions = actor.predict_from_seg5(req['obs'], frames)
                        _send_packet(conn, {
                            'ok': True,
                            'actions': actions,
                            'latency_s': round(time.monotonic() - t0, 4),
                        })
                    except Exception as exc:
                        _send_packet(conn, {'ok': False, 'error': f'{type(exc).__name__}: {exc}'})
                else:
                    _send_packet(conn, {'ok': False, 'error': f'unknown cmd: {cmd!r}'})
    finally:
        srv.close()
        try:
            if sock_p.exists():
                sock_p.unlink()
        except OSError:
            pass
        print('[ACT_DAEMON] stopped cleanly', flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--socket', default=ACT_DAEMON_SOCK_DEFAULT)
    ap.add_argument('--model', default=None)
    ap.add_argument('--repo-root', default=None)
    ap.add_argument('--threads', type=int, default=2)
    ap.add_argument('--device', default='cpu')
    ap.add_argument('--ping', action='store_true', help='Ping running daemon and print JSON info')
    ap.add_argument('--stop', action='store_true', help='Gracefully stop running daemon')
    a = ap.parse_args(argv)
    if a.ping:
        info = ping_act_daemon(a.socket)
        print(json.dumps(info or {'ok': False}))
        return 0 if info else 1
    if a.stop:
        ok = stop_act_daemon(a.socket)
        print(json.dumps({'ok': ok}))
        return 0 if ok else 1
    return serve_daemon(a.socket, model_path=a.model, repo_root=a.repo_root, threads=a.threads, device=a.device)


if __name__ == '__main__':
    sys.exit(main())
