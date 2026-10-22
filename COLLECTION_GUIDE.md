# 은행·저축은행 정기예금 전체 수집

프로젝트 폴더의 Git Bash에서 실행합니다.

```bash
./.venv/Scripts/python.exe FSSapi.py
```

기존 FSS_API_KEY만 사용합니다. 네이버 검색 API와 GMS는 호출하지 않습니다.

## 처리 순서

1. 은행(020000)과 저축은행(030300)에 같은 정기예금 API를 요청합니다.
2. 첫 페이지의 max_page_no를 읽고 마지막 페이지까지 순회합니다.
3. API 전체 건수와 수집한 고유 상품·공시월 수를 대조합니다.
4. 금융회사 코드·상품 코드·공시월 세 값이 같은 금리 옵션만 연결합니다. 페이지 경계를 넘어 연결할 수 있도록 전 페이지를 모은 뒤 묶습니다.
5. 상품 ID는 deposit:금융회사코드:상품코드로 유지합니다. 여러 공시월이 함께 온 경우 최신 공시월을 사용하고 제외한 과거 버전 수를 기록합니다. 기본금리 미공시는 0으로 바꾸지 않습니다.
6. 두 권역이 모두 검증된 경우에만 새 전체 수집본을 저장합니다. 실패한 실행의 원본·상태는 남기고 기존 완성 수집본은 유지합니다.

## 저장 파일

- data/deposits_all.json: 은행·저축은행을 합친 최신 완성 수집본. products 배열은 기존 상품 스키마를 유지하고 상품마다 financial_group과 financial_group_name을 추가합니다.
- data/fss_collections/<실행시각_ID>/raw/<권역>/page_<번호>.json: 인증키와 요청 URL 파라미터를 제외한 API 응답 원본.
- 같은 실행 폴더의 products.json: 해당 실행의 전체 수집본 보관본.
- 같은 실행 폴더의 summary.json: 권역별 상품·금융회사·페이지·옵션 수, 공시월 분포, 기존 39개와의 추가·누락·변경 ID.

기존 data/bank_deposits_page1.json과 storage/chroma는 변경하지 않습니다. 기존 검색 평가의 데이터 해시와 결과를 보존하기 위한 것입니다. 현재 앱은 data/deposits_all.json과 storage/chroma_all을 사용합니다. 수집 후 index_products.py를 실행하면 변경된 본문만 임베딩하고 전체 ID·본문 검증을 통과해야 검색이 활성화됩니다.

## 먼저 읽을 코드

- FSSapi.py: 실행 진입점.
- fss_collection.py의 collect_all(): 두 권역을 순회하고 검증 완료 후 저장하는 전체 흐름.
- collect_group(): 전 페이지 순회와 API 건수 대조.
- normalize_products(): 상품·공시월에 맞는 옵션 연결과 중복 검사.
- build_product_document(): 기존과 같은 검색용 텍스트 구성.

이 수집본은 금감원 API가 제공하는 공시 범위 전체입니다. 금융회사에서 판매하는 모든 상품이나 공식 상품설명서·약관 전체를 확보했다는 뜻은 아닙니다. F2004의 보충 문서 수집은 이 상품 ID를 연결 키로 사용하는 후속 작업입니다.
