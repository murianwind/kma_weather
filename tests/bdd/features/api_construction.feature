# language: ko
# ┌ 키워드 대응표 (Gherkin 한국어 ↔ English) ───────────────────────────────┐
# │ 기능 Feature · 시나리오 Scenario · 시나리오 개요 Scenario Outline · 예 Examples │
# │ 조건 Given (먼저) · 만일 When (만약) · 그러면 Then · 그리고 And · 하지만 But    │
# └──────────────────────────────────────────────────────────────────────────────┘
기능: 코디네이터가 만드는 API 객체
  코디네이터는 Home Assistant 를 API 객체에 넘겨 주소 조회 요청에 설치 ID 를 싣고,
  중기예보·특보 구역코드는 객체에 저장하지 않고 조회할 때마다 받아야 합니다.

  시나리오: 코디네이터가 만든 API 는 Home Assistant 설치 ID 를 주소 조회 User-Agent 에 싣는다
    조건 설치 ID 가 "0123456789abcdef0123456789abcdef" 인 Home Assistant 가 있다
    만일 코디네이터가 만들어진다
    그리고 API 가 좌표의 주소를 조회한다
    그러면 주소 조회 요청의 User-Agent 는 "HomeAssistant-KMA-Weather/0123456789ab" 이다

  시나리오: 설치 ID 를 읽지 못해도 API 키에서 만든 값은 보내지 않는다
    # 보안 점검(low): 이전에는 API 키의 SHA-1 앞 12자리를 외부(Nominatim)에 보냈다.
    조건 설치 ID 를 읽지 못하는 Home Assistant 가 있다
    만일 코디네이터가 만들어진다
    그리고 API 가 좌표의 주소를 조회한다
    그러면 주소 조회 요청의 User-Agent 는 "HomeAssistant-KMA-Weather" 이다

  시나리오: 설정에 구역코드가 들어 있어도 API 객체에는 저장되지 않는다
    조건 설치 ID 가 "0123456789abcdef0123456789abcdef" 인 Home Assistant 가 있다
    그리고 설정 항목에 기온구역 "11B10101", 육상구역 "11B00000" 이 들어 있다
    만일 코디네이터가 만들어진다
    그러면 API 에는 기온구역과 육상구역이 저장되어 있지 않다
