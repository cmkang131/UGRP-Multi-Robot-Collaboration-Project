import re,sys
old=open('main.paper-v2.4.tex').read()
pre=old[:old.index('\\title{')]
body=old[old.index('\\section{문제 설정}'):old.index('\\clearpage\n\\section{논의와 한계}')]
bib=old[old.index('\\begin{thebibliography}'):]
# demote headings in stage-3 body
body=body.replace('\\subsection{','\\subsubsection{')
body=body.replace('\\section{문제 설정}','\\subsection{설정: 동기, 설정, 그 설정이 일으키는 것}\\label{sec:s3-setup}')
body=body.replace('\\section{결과}','\\subsection{결과}')
labels={'\\subsubsection{결정당 출력 예산}':'sec:s3-budget','\\subsubsection{한 번에 다섯 걸음}':'sec:s3-h5',
 '\\subsubsection{단일 실패점 확인}':'sec:s3-spof','\\subsubsection{해결책과 비용}':'sec:s3-cost',
 '\\subsubsection{3대 판 (실물 크기)}':'sec:s3-three','\\subsubsection{부록급 결과}':'sec:s3-extra'}
for h,l in labels.items():
    assert body.count(h)==1,h; body=body.replace(h,h+'\\label{'+l+'}')
R=[('그 조건은 4.7에서 다룬다','그 조건은 \\ref{sec:s3-extra}절에서 다룬다'),
   ('8k, 24k, 32k 조건으로 4.5에서 다룬다','8k, 24k, 32k 조건으로 \\ref{sec:s3-cost}절에서 다룬다'),
   ('$H{=}1$의 호출 수와 비용은 4.5에 있다.','$H{=}1$의 호출 수와 비용은 \\ref{sec:s3-cost}절에 있다.'),
   ('판당 호출 수가 늘어난다(4.6)','판당 호출 수가 늘어난다(\\ref{sec:s3-three}절)'),
   ('결과는 4.7에 있다.','결과는 \\ref{sec:s3-extra}절에 있다.'),
   ('Bolt E4B를 쓴다(4.4)','Bolt E4B를 쓴다(\\ref{sec:s3-spof}절)'),
   ('3.3에서 본 것처럼','\\ref{sec:s3-budget}절에서 본 것처럼'),
   ('3.4의 동기','\\ref{sec:s3-h5}절의 동기'),
   ('실물 3대 검증은 5장에서 다룬다','3차원과 실물 쪽 진행은 \\ref{sec:demo}절에 적었다'),
   ('3.3의 16k 고정 예산에서','\\ref{sec:s3-budget}절의 16k 고정 예산에서'),
   ('다만 Gemma 4 26B-A4B의 두 칸(11/11, 11/11)은 끝난 판이 12보다 적다.','다만 Gemma 4 26B-A4B의 3대씩 나누기(11/11)는 끝난 판이 12보다 적다.'),
   ('같은 판에서 3대씩 나누기는 Super 3/3, Bolt E4B 5/6이었고, 로봇별 작성은 Super 5/5, Bolt E4B 4/4였다.','같은 판에서 3대씩 나누기는 Super 4/4, Bolt E4B 5/7이었고, 로봇별 작성은 Super 5/5, Bolt E4B 5/5였다. 큰 모델 Ultra의 팀장 16k도 끝난 5판에서 0/5였다.'),
   ('3대씩 나누기는 5/5와 3/3이었다.','3대씩 나누기는 8/8과 5/5였다.'),
   ('칸마다 끝난 판이 3개에서 6개뿐이라','칸마다 끝난 판이 4개에서 8개뿐이라'),
   ('자기 블록만 본 조건은 세 모델을 합쳐 0/13(Super 0/4, Gemma 4 26B-A4B 0/2, Bolt E4B 0/7)','자기 블록만 본 조건은 세 모델을 합쳐 0/14(Super 0/4, Gemma 4 26B-A4B 0/2, Bolt E4B 0/8)'),
   ('부록에 둘 만한 결과를 세 가지 적는다.','본 흐름에서 벗어난 결과를 세 가지 적는다.'),
   ('\\subsubsection{부록급 결과}','\\subsubsection{그 밖의 결과}'),
   ('caption{부록급 결과(','caption{그 밖의 결과('),
]
for a,b in R:
    if body.count(a)!=1: print('MISS',a[:40],body.count(a)); continue
    body=body.replace(a,b)
new=open('../report_front.tex').read()+body+open('../report_back.tex').read()+bib
open('main.tex','w').write(pre+new)
print(len(re.findall(r'\\TODO',pre+new)),'TODO')
