# Tool 정의와 HTTP API

모든 외부 Tool은 이름, 언제 사용하는지에 대한 설명, 입력 JSON Schema와 실행 함수로 등록한다. [카탈로그 JSON](tool-catalog.json)에 실제 입력 규격이 있다. 성공은 ok와 data, 실패는 ok=false와 error.code, error.message로 표현한다.

|Tool|입력|판단에 쓰는 출력|
|---|---|---|
|search_products|상품 유형, 가입 채널, 선택적으로 금액·기준일·적립 방식|criteria, basis, candidates, needs_confirmation, excluded_counts|
|get_product_detail|후보의 유형·회사 코드·상품 코드, 선택적으로 금액·기준일|공시월·가입 대상·우대 조건·기본금리·금액 판정·기간 상태|
|search_financial_companies|회사 코드 또는 회사명|회사명·공식 홈페이지·콜센터·공시월|

새 외부 Tool은 finance_tools의 조회 함수를 만들고 tools.make_tools의 정의 목록에 설명·스키마·필수 인자를 등록한다. BAD_ARGUMENT는 조건을 다시 받고, INVALID_KEY는 키 설정 안내, NOT_FOUND와 NO_DATA는 해당 후보 보류, UPSTREAM_ERROR는 해당 조회 실패로 기록한다. 일정 저장은 사용자가 이미 선택한 내용을 HTTP API로 처리한다.

|메서드와 경로|요청|응답|
|---|---|---|
|POST /api/chat|session_id(UUID), message|run_id, mode, conditions, answer, accepted, excluded, errors, basis, companies, events, evaluation|
|POST /api/plans|상품 유형, 회사·상품 코드, 상품명, 공시월, review_at·end_at(시간대 필수)|201, plan과 overlaps|
|GET /api/plans|없음|시작 시각순 일정 목록|
|GET /api/plans/{id}|일정 식별자|일정 상세|
|PUT /api/plans/{id}|생성과 같은 전체 내용|변경된 plan과 overlaps|
|DELETE /api/plans/{id}|일정 식별자|204|
|GET /api/logs|없음|세션별 이벤트 수와 마지막 시각|
|GET /api/logs/{session_id}|세션 UUID|발생 순서의 이벤트 목록|
|DELETE /api/logs/{session_id}|세션 UUID|204|

검토 시간은 한국 표준시로 정규화한다. 기존 시작 < 새 종료 및 기존 종료 > 새 시작이면 겹침으로 알린다. 맞닿은 일정은 겹치지 않는다. 없는 자원은 404, 잘못된 입력은 422다. 요청·응답 필드 전체는 서버의 /docs와 [OpenAPI 명세](openapi.json)에서 확인할 수 있다. 단일 사용자 로컬 앱이므로 서버는 127.0.0.1에서 실행한다.
