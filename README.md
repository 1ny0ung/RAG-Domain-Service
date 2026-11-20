# Finlens | 12개월 예·적금 검토 플래너

**SSAFY AI 코어 프로젝트 3회차 · 개인 프로젝트**

목돈을 한 번에 맡길 때와 매달 일정 금액을 모을 때는 비교할 상품과 납입 한도가 다릅니다. Finlens는 자연어 요청에서 예금·적금 유형, 금액, 가입 경로와 희망 금리를 읽고 금융감독원 공시에서 조건에 맞는 **은행권 12개월 상품을 최대 두 개** 찾습니다. 사용자는 후보의 가입 조건과 은행 확인처를 확인하고, 다시 검토할 날짜와 시간을 저장할 수 있습니다.

[공식 셀프 체크리스트 · 캡처 포함](planner/docs/2026-11-20-final/Finlens_셀프체크리스트.xlsx) · [3회차 최종 검증 보고서](planner/docs/2026-11-20-final/report.html) · [이전 2회차 RAG 프로젝트 README](README-round2.md)

## 사용 예시

1. **“스마트폰으로 가입할 12개월 예금에 300만 원을 넣고 싶어. 은행 연락처도 알려 줘.”** 가입 경로와 예치 가능 금액을 확인한 후 세전 연 기본금리순으로 후보를 보여 줍니다. 화면에서 가입 대상, 우대조건, 은행 연락처, 공시월을 함께 확인할 수 있습니다.
2. **“같은 조건에서 인터넷으로 바꿔 줘.”** 같은 대화에서 금액과 기간을 유지하고 가입 경로만 바꿉니다. “두 개보다 부족하면 인터넷도 허용해”처럼 대안을 명시하면 이미 찾은 후보를 유지한 채 추가로 조회합니다.
3. 후보 카드의 **검토 일정 잡기**에서 시작·종료 시각을 선택합니다. 같은 시간에 다른 일정이 있으면 겹치는 일정을 알려 주고 저장합니다. **검토 일정** 화면에서 시간을 수정하거나 일정을 삭제할 수 있습니다.

![실제 금감원 공시로 조회한 스마트폰 예금 후보 두 개와 은행 확인처](planner/docs/2026-11-20-final/comparison.png)

[후속 요청 결과](planner/docs/2026-11-20-final/followup.png) · [검토 일정 화면](planner/docs/2026-11-20-final/schedule.png) · [재계획이 발생한 실행 화면](planner/docs/2026-11-20-final/replan.png)

## 실행 방법

Windows PowerShell에서 **저장소 루트**를 열고 최초 한 번 전용 가상환경을 준비합니다. 프로젝트 검증에는 Python 3.12를 사용했습니다.

```powershell
python -m venv .venv-planner
.\.venv-planner\Scripts\python.exe -m pip install -r planner/requirements.txt
```

저장소 루트의 `.env`에 아래 두 항목을 설정합니다. `FSS_API_KEY`는 금감원 공시 조회에, `GMS_API_KEY`는 Claude의 요청 분석과 이상 실행 진단에 사용합니다. 기존 파일이 있으면 해당 항목만 추가합니다. [금감원 인증키 신청](https://finlife.fss.or.kr/finlife/api/finlifeApiKey/list.do?menuNo=700034) · [SSAFY GMS](https://gms.ssafy.io/web/)

```dotenv
FSS_API_KEY=본인의_금감원_인증키
GMS_API_KEY=본인의_GMS_인증키
```

다음 명령으로 서버를 시작합니다. FastAPI가 HTML·CSS·JavaScript 화면도 함께 제공합니다.

```powershell
.\.venv-planner\Scripts\python.exe -m uvicorn planner.api:create_app --factory --host 127.0.0.1 --port 8019
```

브라우저에서 [Finlens](http://127.0.0.1:8019) 또는 [대화·일정·로그 API 문서](http://127.0.0.1:8019/docs)를 엽니다. 사용하는 동안 터미널을 열어 두고, 종료할 때는 `Ctrl+C`를 누릅니다. 개인 일정과 실행 로그는 `planner/storage/planner.sqlite3`에 저장됩니다.

## 구현 범위

| 요구사항 | 구현한 동작 |
|---|---|
| F3001~F3004 · 외부 Tool | 금감원 정기예금·적금·금융회사 API를 후보 검색, 상품 상세, 은행 확인처 검색에 연결했습니다. 공시에서 금리나 금액 범위를 확인할 수 없으면 그 이유를 표시합니다. |
| F3005~F3011 · 메인 Agent | LangGraph가 요청 분석 → 작업 계획 → Tool 실행 → 제약 판단 → 응답을 수행합니다. 후보가 부족하면 사용자가 허용한 경로 안에서 최대 두 번 재계획하고 이전 조회 결과를 재사용합니다. 세션별로 직전 대화의 조건을 유지합니다. |
| F3012~F3014 · 실행 기록 | 독립된 로깅 Agent가 단계, 판단 이유, Tool 입출력과 소요 시간을 SQLite에 기록합니다. 화면에서 세션별 기록을 조회하고 삭제할 수 있습니다. |
| F3015~F3019 · 일정·서버·화면 | FastAPI로 대화, 검토 일정 생성·조회·수정·삭제, 실행 기록 API를 제공합니다. 화면에 처리 중 상태, 재계획 지점, 오류 안내를 표시합니다. |
| F3020 · 선택 심화 | 같은 인자의 반복 호출, 과다 재계획, 계획 밖 호출을 규칙으로 탐지합니다. 이상이 발견된 실행만 GMS의 `claude-haiku-5-5`로 원인을 진단합니다. |

비교 기준은 은행권 12개월 상품의 **공시 기본금리**입니다. 예금은 일시 예치액, 적금은 월 납입액으로 가입 범위를 확인합니다. 희망일과 실제 공시 기준이 다르면 응답에 공시월과 추정 여부를 표시합니다. 개인별 우대금리와 최종 가입 가능 여부는 해당 은행에서 확인해야 합니다. [데이터 출처와 API 이용 조건](planner/README.md)

## 검증 결과와 제출 자료

2026년 11월 20일 기준 **자동 테스트 22개, 금감원 Tool 검사 11개, 대표 시나리오 5개**가 통과했습니다. 실제 GMS·금감원 연동 요청에서는 300만 원 예금 후보 두 개와 은행 연락처를 **2.75초**에 받았습니다(1회 측정). 실패·재계획·상한 도달은 금리와 가입 경로를 고정한 검증상품으로 재현했습니다. 공식 셀프 체크리스트는 **32개 중 통과 28개, 미선택 심화에 해당하는 4개는 해당없음**이며 통과 항목마다 실행 화면 또는 로그 캡처가 들어 있습니다.

| 제출 자료 | 파일 |
|---|---|
| 요구사항과 설계 | [기능별 요구사항](planner/docs/requirements.md) · [Agent 설계](planner/docs/agent.md) |
| Tool과 HTTP API | [Tool 정의 및 API 명세](planner/docs/tools-api.md) · [OpenAPI JSON](planner/docs/openapi.json) |
| 실제 실행 근거 | [금감원 조회 전체 로그](planner/docs/2026-11-20-final/live-run.json) · [5개 대표 시나리오](planner/docs/2026-11-20-final/scenarios.json) · [이상 진단 결과](planner/docs/2026-11-20-final/gms-diagnosis.json) |
| 최종 점검 | [공식 체크리스트](planner/docs/2026-11-20-final/Finlens_셀프체크리스트.xlsx) · [체크 항목별 추가 증빙](planner/docs/2026-11-20-final/checklist-evidence.json) · [회귀 테스트 결과](planner/docs/2026-11-20-final/tests.txt) |
| 구현 소스 | [메인 Agent](planner/agent.py) · [도메인 Tool](planner/finance_tools.py) · [이벤트와 로깅](planner/events.py) · [FastAPI](planner/api.py) · [화면](planner/web/) |

저장소 루트에서 다음 명령으로 자동 테스트를 다시 실행할 수 있습니다.

```powershell
.\.venv-planner\Scripts\python.exe -m unittest -v planner.test_tools planner.test_service
```
