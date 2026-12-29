# Slack Bot Token 설정 가이드

minerva-trader가 #minerva-trader 채널에 알림을 보내려면 Slack Bot Token이 필요합니다.

## 1단계: Slack App 생성

1. https://api.slack.com/apps 접속
2. **Create New App** → **From scratch**
3. App Name: `Minerva Trader`
4. Workspace: 현재 사용 중인 워크스페이스 선택
5. **Create App**

## 2단계: Bot Token Scopes 설정

1. 왼쪽 메뉴 **OAuth & Permissions** 클릭
2. **Scopes** → **Bot Token Scopes**에서 추가:
   - `chat:write` (메시지 전송)
   - `chat:write.public` (공개 채널에 초대 없이 전송)

## 3단계: 앱 설치 & 토큰 복사

1. 같은 페이지 상단 **Install to Workspace** 클릭
2. 권한 허용
3. **Bot User OAuth Token** 복사 (`xoxb-` 으로 시작)

## 4단계: .env에 설정

```
SLACK_BOT_TOKEN=xoxb-your-token-here
SLACK_CHANNEL_ID=C0D0N7D8EDR
```

## 5단계: 테스트

```bash
curl -X POST https://slack.com/api/chat.postMessage \
  -H "Authorization: Bearer xoxb-your-token-here" \
  -H "Content-Type: application/json" \
  -d '{"channel":"C0D0N7D8EDR","text":"Minerva Trader test message"}'
```

응답에 `"ok": true`가 나오면 성공!

## 채널 ID 참고

- #minerva-trader: `C0D0N7D8EDR`
