# Slack setup (≈10 minutes)

You need **two tokens**: a **Bot token** (`xoxb-…`) and an **App-level token** (`xapp-…`). The manifest below configures everything else for you.

## 1. Create the app from a manifest
1. Go to **https://api.slack.com/apps** → **Create New App** → **From a manifest**.
2. Pick your workspace → **Next**.
3. Choose the **YAML** tab, delete what's there, paste the manifest below → **Next** → **Create**.

```yaml
display_information:
  name: Proposal Assistant
  description: Turns client discovery-call transcripts into tailored proposals.
features:
  bot_user:
    display_name: Proposal Assistant
    always_online: true
  app_home:
    messages_tab_enabled: true
    messages_tab_read_only_enabled: false
oauth_config:
  scopes:
    bot:
      - chat:write          # post messages
      - files:read          # download the uploaded transcript
      - files:write         # upload the DOCX proposal
      - channels:history    # read messages in public channels it is in
      - groups:history      # ...and private channels
      - im:history          # ...and direct messages
      - app_mentions:read
settings:
  event_subscriptions:
    bot_events:
      - message.channels
      - message.groups
      - message.im
      - app_mention
  interactivity:
    is_enabled: true        # needed for the [Approve] / [Regenerate] buttons
  org_deploy_enabled: false
  socket_mode_enabled: true # no public URL needed
  token_rotation_enabled: false
```

> If Slack rejects the manifest, read the error message: it names the line. Indentation lost while pasting is the usual cause.

## 2. Create the App-level token (`xapp-…`), used by Socket Mode
1. In the app's settings, open **Basic Information** → scroll to **App-Level Tokens** → **Generate Token and Scopes**.
2. Name: `socket`. Add the scope **`connections:write`** → **Generate**.
3. Copy the `xapp-…` token.

## 3. Install the app and get the Bot token (`xoxb-…`)
1. Open **Install App** (or **OAuth & Permissions**) → **Install to Workspace** → **Allow**.
2. Copy the **Bot User OAuth Token** (`xoxb-…`).

## 4. Put the tokens in `.env`
In the `proposal-assistant` folder, copy `.env.example` to `.env` and fill in:
```
SLACK_BOT_TOKEN=xoxb-...
SLACK_APP_TOKEN=xapp-...
GROQ_API_KEY=...
GEMINI_API_KEY=...
```
**Never paste tokens into chat, commits or screenshots.** If one leaks, regenerate it on the same page.

## 5. Create the demo channel
1. In Slack, create a channel, e.g. **`#brightline-proposal`** (one channel = one client engagement).
2. In that channel, type: `/invite @Proposal Assistant`.

That's it. The bot will respond once the app is running.

## If you change scopes later
Slack asks you to **reinstall** the app (Install App → Reinstall). The bot token usually stays the same.
