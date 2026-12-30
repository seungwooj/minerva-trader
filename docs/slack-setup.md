# Slack Bot Token Setup Guide

minerva-trader needs a Slack Bot Token to send notifications.

## Step 1: Create Slack App

1. Go to https://api.slack.com/apps
2. **Create New App** → **From scratch**
3. App Name: `Minerva Trader`
4. Workspace: select your workspace
5. **Create App**

## Step 2: Bot Token Scopes

1. Left menu **OAuth & Permissions**
2. **Scopes** → **Bot Token Scopes**:
   - `chat:write`
   - `chat:write.public`

## Step 3: Install & Copy Token

1. **Install to Workspace** at the top
2. Approve permissions
3. Copy **Bot User OAuth Token** (starts with `xoxb-`)

## Step 4: Configure .env

```
SLACK_BOT_TOKEN=xoxb-your-token-here
SLACK_CHANNEL_ID=your_channel_id_here
```

## Step 5: Test

```bash
curl -X POST https://slack.com/api/chat.postMessage \
  -H "Authorization: Bearer xoxb-your-token-here" \
  -H "Content-Type: application/json" \
  -d '{"channel":"YOUR_CHANNEL_ID","text":"Minerva Trader test message"}'
```

Response `"ok": true` means success.

## Finding Channel ID

Right-click a channel → **View channel details** → scroll to bottom to find the Channel ID.
