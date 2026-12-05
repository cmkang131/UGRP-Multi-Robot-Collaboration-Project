"""Cache and verify the exact PR #733 controller files used by the Windows runner."""
import argparse
import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from prepare import ROOT

REVISION = '12182161097b85aed6aed383c6c5fa4b62e255dc'
SOURCE_URL = 'https://raw.githubusercontent.com/cmkang131/UGRP-Multi-Robot-Collaboration-Project'
FILES = {
    'real_robot/pick_brain.py':
        '3018a44a13bdb555539fbaa5d301822cd7d6082fed976afe56525d892387ef6a',
    'solo_pipeline/harness/approach_survey_v1.py':
        '7b5b62c11e6f8216cb4c5e91c4eb6a09d1a28b9c549c13ecbb188659de6848a8',
    'solo_pipeline/harness/approach_survey_v1_parts/approach_core.py':
        '9485c475c8c4a389652a447dcbe60319b700497693a2055f882718a99064cc9b',
    'solo_pipeline/harness/approach_survey_v1_parts/survey_observe.py':
        '89960db1d1d4b508d46709e1e01b5ea9645c3e8410d2bca0a2d092e81b5b46f6',
    'solo_pipeline/harness/approach_survey_v1_parts/ground_projection.py':
        '40061b30e827385f2a29e70b6b2692fce839625bdb8de5e370c28290fab1ffd9',
    'solo_pipeline/harness/approach_survey_v1_parts/face_align.py':
        'cf0f7f1d8c69c406a7c688edf8d2d988aa257b3825d5df369a824011e6ce0624',
}


UGRP1_FILES = {
    'configs/real_robot/ugrp1.json':
        '3557c67deb7e72f12da8dfb7c7ee82fe8a02763cd81968878a230d581cf28ae7',
    'real_robot/adapter.py':
        '6acb61ab43d56b160409c0f3bf2e3a8ab37944bf4ba139c513837a3191091ab3',
    'real_robot/calibration.py':
        '66d6133c295b69adc76beca8a45e022d04eebf2fbc6d91d9165c09c1a77f960a',
    'real_robot/camera_warp.py':
        '4b1d72ebd24885c3f6fa7129c9fa3ef752e38f79f1e1f77500d1f8aa76eec0dc',
    'real_robot/executor.py':
        '9db4a2ae889545205eb884612f27710d6f79e11ba7e22368efc021a650eda975',
    'solo_pipeline/harness/grasp_act_contract.py':
        '6bc58d6f9707abd5d854c6dbbb63357ed14dab6c37bcf055ddd8d1d66d171056',
    'solo_pipeline/harness/seg_frontend_v1.py':
        '5b1b6a85aceb7b4a414e15c38c94b8c40f6507cbcd879584f8b48305acfed2a2',
}


def prepare(*, download=False, ugrp1_profile=False):
    root = ROOT / 'runtime' / 'pr733'
    files = FILES | UGRP1_FILES if ugrp1_profile else FILES
    for name, digest in files.items():
        path = root / name
        if path.is_file():
            data = path.read_bytes()
        elif download:
            with urlopen(f'{SOURCE_URL}/{REVISION}/{name}', timeout=20) as response:
                data = response.read(100_000)
        else:
            raise FileNotFoundError(f'PR #733 source file missing: {name}')
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f'PR #733 source checksum mismatch: {path}')
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
                staged = Path(temp.name)
                temp.write(data)
            try:
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
    return root


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ugrp1-profile', action='store_true')
    args = parser.parse_args()
    prepare(download=True, ugrp1_profile=args.ugrp1_profile)
    print(f'PR #733 pick controller verified ({REVISION[:8]})')
