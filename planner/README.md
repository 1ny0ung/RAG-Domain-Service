# Finlens 금융상품 검토 플래너

은행권 12개월 예금·적금을 공시 기본금리로 비교하고, 확인할 상품의 검토 일정을 저장하는 개인용 FastAPI 서비스다. 화면에서 상품 비교, 검토 일정, 실행 기록을 사용할 수 있다.

## 실행

저장소 루트에서 PowerShell로 실행한다.

```powershell
cd C:\SSAFY\rag-domain-service
python -m venv .venv-planner
.\.venv-planner\Scripts\python -m pip install -r planner/requirements.txt
.\.venv-planner\Scripts\python -m uvicorn planner.api:create_app --factory --host 127.0.0.1 --port 8019
```

브라우저에서 [서비스](http://127.0.0.1:8019)와 [FastAPI 문서](http://127.0.0.1:8019/docs)를 연다. SQLite 기본 위치는 planner/storage/planner.sqlite3이다. 단일 사용자·단일 서버 프로세스를 기준으로 한다.

금감원 금융상품 한눈에에서 개인 인증키를 발급해 저장소 루트 .env의 FSS_API_KEY에 둔다. 교육 공지의 GMS 경로를 쓰려면 SSAFY GMS에서 발급받은 키를 같은 파일의 GMS_API_KEY에 둔다. 이전 프로젝트의 GMS_KEY도 인식한다. 모델은 claude-haiku-5-5이며, GMS의 Anthropic 경로에 같은 키를 x-api-key 헤더로도 보낸다. GMS 키가 없으면 제한된 규칙 모드로 상품 유형·채널·금액·최저 기본금리·날짜를 추출한다. 화면에 현재 모드가 표시된다. [SSAFY GMS](https://gms.ssafy.io/web/)

예를 들어 “스마트폰 예금에 300만원을 넣고 싶어. 은행 연락처도 알려 줘.”로 조회하고, “같은 조건에서 인터넷으로 바꿔줘”로 조건을 변경한다. 후보에서 **검토 일정 잡기**를 눌러 시작·종료 시각을 선택한다.

## 제출 자료

- [기능별 요구사항과 기획 검증](docs/requirements.md)
- [LangGraph와 로깅 Agent 설계](docs/agent.md)
- [Tool 정의 및 API 명세](docs/tools-api.md) · [OpenAPI JSON](docs/openapi.json)
- [11월 20일 최종 기능 점검 및 실행 화면](docs/2026-11-20-final/report.html) · [항목별 검증 기록](docs/verification.md) · [5개 대표 시나리오 로그](docs/scenarios.json)
- [실제 금감원 요청과 처리 시간](docs/live-run.json) · [비교 화면](docs/comparison.png) · [일정 화면](docs/schedule.png)

2일차 필수 기능은 F3005~F3019이며, 3일차 심화는 F3020 로그 이상 진단을 선택했다. 필수 그래프·이벤트와 세 외부 Tool을 유지하며, 이상일 때만 모델 진단을 요청한다. 검증은 저장소 루트에서 다음 명령으로 재현한다.

```powershell
.\.venv-planner\Scripts\python -m unittest -v planner.test_tools planner.test_service
```

아래는 1일차 당시 설계와 외부 API 출처 기록이다. 최종 재계획 상한은 세 가입 경로 중 최초 경로를 제외한 2회다.

# Finlens · 12개월 예·적금 비교와 검토 일정

목돈을 한 번에 맡기거나 매달 일정 금액을 모으려는 사용자가 은행권 상품 두 개를 비교하고, 조건을 다시 확인할 날짜와 시간을 정하는 개인 프로젝트다. 1일차에는 외부 데이터를 읽는 Tool 세 개를 구현했다. 다음 단계의 Agent가 호출할 진입점은 `planner.tools.TOOLS[name].run(**args)`다.

## 실행과 확인

저장소 루트에서 다음 명령을 실행한다. Python 3.10 이상과 금감원 인증키를 사용한다.

```powershell
cd C:\SSAFY\rag-domain-service
python -m pip install -r planner/requirements.txt
python -m planner.tools --record
python -m unittest -v planner.test_tools
```

인증키 이름은 `FSS_API_KEY`다. 프로세스 환경변수, `planner/.env`, 저장소 루트의 `.env` 순으로 값이 있는 설정을 사용한다. 현재 구성에서는 루트의 키를 그대로 쓸 수 있다. `--record`는 검증 성공 시 [day1-live.json](day1-live.json)에 조회 시각, API별 건수·공시월, 검사 결과와 비교 사례를 저장한다. 이 옵션을 생략하면 터미널에서만 확인한다.

## 외부 데이터와 이용 조건

금융감독원 ‘금융상품 한눈에’에 HTTPS GET 요청을 보낸다. 세 API 모두 같은 키를 쓰며, `topFinGrpNo=020000`으로 은행권을 지정하고 `pageNo`를 증가시켜 마지막 페이지까지 조회한다. 개인 키의 조회 한도는 1일 10,000건이고, 이 세 API는 기본적으로 페이지당 100건이다. 발급받은 키는 제3자에게 양도하거나 사용하게 할 수 없다. 상품 비교에는 금감원 공시월과 출처를 표시하고 가입 대상·우대조건은 해당 은행에서 최종 확인한다. [금감원 오픈 API 이용 안내](https://finlife.fss.or.kr/finlife/main/contents.do?menuNo=700029) · [인증키 신청 및 이용약관](https://finlife.fss.or.kr/finlife/api/finlifeApiKey/list.do?menuNo=700034)

| 실제 API | 사용하는 값 | 쓰임 |
| --- | --- | --- |
| [정기예금](https://finlife.fss.or.kr/finlifeapi/depositProductsSearch.json) | 회사·상품 코드, 공시월, 가입 방법, 가입 한도, 기간별 기본·최고금리 | 목돈을 한 번 예치하는 상품 검색 |
| [적금](https://finlife.fss.or.kr/finlifeapi/savingProductsSearch.json) | 같은 상품·금리 필드와 적립 방식, 월 납입 범위 문구 | 정액·자유적립 옵션을 구분해 검색 |
| [금융회사](https://finlife.fss.or.kr/finlifeapi/companySearch.json) | 회사 코드, 회사명, 홈페이지, 대표 전화번호, 공시월 | 상세 조건을 확인할 공식 연락처 검색 |

실행 시 링크에 해당하는 JSON 주소로 인증 파라미터 `auth`를 전송한다. 검증 기록에는 키를 제외한 주소만 남긴다.

## 1일차 요구사항과 구현

| 요구사항 | 호출과 결과 |
| --- | --- |
| F3001 공통 규약 | `catalog()`는 이름·설명·JSON Schema를 반환한다. 세 Tool 모두 성공 시 `{"ok":true,"data":{…}}`, 실패 시 `{"ok":false,"error":{"code":"…","message":"…"}}`를 반환한다. |
| F3002 후보 검색 | `search_products(product_type, channel, amount_krw?, requested_on?, saving_method?)`는 같은 상품군의 12개월 옵션을 기본금리순으로 정렬한다. 상위 두 상품, 조건 확인이 필요한 상품, 제외 사유별 건수, 희망 기준일·실제 조회일·공시월을 돌려준다. |
| F3003 상세 조회 | `get_product_detail(product_type, company_code, product_code, amount_krw?, requested_on?)`는 선택한 상품의 12개월 옵션별 기본·최고금리, 우대조건, 가입 대상, 금액 범위를 돌려준다. 옵션이 없으면 빈 목록, 금리 미공시는 `null`, 기간·금리 판단이 어려우면 ‘확인 필요’로 표시한다. |
| F3004 금융회사 검색 | `search_financial_companies(query)`는 회사 코드 완전 일치 또는 회사명 부분 일치로 공식 홈페이지와 콜센터를 찾는다. 일치하는 회사가 없으면 `NO_DATA`를 반환한다. |

`product_type`은 `deposit` 또는 `saving`, `channel`은 스마트폰·인터넷·영업점 중 하나다. 적금의 기본 방식은 정액적립식이며 자유적립식을 지정할 수 있다. 금액은 원 단위 양의 정수다. 입력 오류는 `BAD_ARGUMENT`, 인증 오류는 `INVALID_KEY`, 상세 식별자가 없으면 `NOT_FOUND`, 빈 검색은 `NO_DATA`, 연결·응답·호출 한도 문제는 `UPSTREAM_ERROR`다.

기존 Finlens와 동일하게 회사 코드·상품 코드·공시월이 일치하는 기본 정보와 옵션을 결합한다. 상품별 최신 공시월만 사용하며, 적금에서는 적립 방식까지 구분한다. 같은 상품의 금리 옵션이 여러 개여도 검색 결과 한 자리를 차지한다. 우대금리는 참고값이며 순위는 세전 연 기본금리로 계산한다. 금액을 지정한 경우 공시로 상·하한을 모두 확인할 수 있어야 순위에 넣는다. 회전주기만 확인되는 상품도 별도로 표시한다. 비교 결과는 개인별 가입 가능 여부를 보증하지 않는다.

희망일에 해당하는 공시를 확보할 수 없으면 현재 제공된 공시를 사용하고 `basis.is_estimate`와 사유를 표시한다. 월별 공시이므로 가입일의 확정 금리와 다를 수 있다. 과거·미래의 금리를 계산하지 않는다.

## 사용자 요청 세 가지와 판단 순서

1. **“목돈 300만 원을 12개월 맡길 건데 스마트폰으로 가입할 예금 두 개를 비교해 줘.”** 정기예금·스마트폰·300만 원으로 검색하고 두 후보의 상세를 조회한다. 금액 범위를 확인한 후보끼리 기본금리를 비교하고, 가입 대상과 회전주기 여부를 함께 확인한다.
2. **“매달 20만 원씩 1년 모을 수 있어. 스마트폰으로 가입하는 정액적금 중 두 개를 골라 줘.”** 적금·정액적립식·월 20만 원으로 검색한다. 총 납입액 240만 원을 월 한도와 비교하면 결과가 달라지므로 월 납입액을 사용한다. 우대금리와 조건을 상세에서 따로 확인한다.
3. **“스마트폰 후보가 부족하면 인터넷 가입도 괜찮아. 은행 확인처와 11월 20일 오후 2시 검토 일정을 잡아 줘.”** 먼저 스마트폰으로 조회한 뒤 후보가 부족할 때만 사용자가 허용한 인터넷 조건으로 다시 검색한다. 회사 코드로 공식 확인처를 찾아, 선택한 상품과 일정을 연결한다. 1일차 기록에서는 인터넷 조건 조회를 별도로 재현했다.

## 다음 단계에 넘길 설계

메인 Agent는 자금 성격·금액·가입 경로·희망일을 파악하고 필요한 Tool을 선택한다. 검색 결과가 부족하면 명시적으로 허용한 조건만 바꿔 재조회한다. 금리나 가입 한도를 확정할 수 없으면 이유와 연락처를 안내한다. 결과가 같은 요청을 반복하지 않고, 재계획은 최대 세 번으로 제한하는 설계다. 실행 기록은 별도 구독자가 수집하도록 설계해 상품 판단과 기록 역할을 구분한다.

저장할 자원은 **상품 검토 일정**이다. 사용자가 선택한 상품 유형·회사 코드·상품 코드·공시월과 시간대가 포함된 검토 일시를 함께 보관한다. 예를 들어 `review_at = 2026-11-20T14:00:00+09:00`이다. 같은 이름의 상품이나 다른 공시월의 금리가 뒤섞이지 않도록 복합 식별자를 유지한다. 다음 단계에서 FastAPI와 SQLite로 일정 생성·조회·수정·삭제 및 Agent 실행 기록을 연결한다.

## 검증 기록 읽기

[실행 기록](day1-live.json)의 `sources`는 실제 금감원 응답, `checks`는 Tool별 정상·빈 입력·키 누락과 없는 회사·없는 상품 검사, `examples`는 세 사용자 요청의 조회 결과다. 빈 입력과 키 누락은 외부 호출 전에 처리한다. [오프라인 테스트](test_tools.py)는 페이지 간 옵션 결합, 수치 정렬, 누락값과 실제 0의 구분, 적금 월 한도, 기존 Finlens 예금 수집본과의 호환성을 확인한다.

## 11월 20일 Claude 전환 후 재점검

[필수 기능별 판정과 실행 화면 6장](docs/2026-11-20-claude/report.html) · [수정 전 세 가지 오류의 재현 기록](docs/2026-11-20-claude/challenge.json)

[공식 셀프 체크리스트 작성본](docs/2026-11-20-final/Finlens_셀프체크리스트.xlsx) · [추가 검증 기록](docs/2026-11-20-final/checklist-evidence.json)
