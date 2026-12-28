<!-- readme-banner:start -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner/en/banner.dark.still.png">
  <img alt="OneBot Fleet" src="assets/banner/en/banner.light.still.png" width="960">
</picture>
<!-- readme-banner:end -->

[简体中文](README.md) | [English](README.en.md)

# OneBot Fleet

OneBot Fleet is a local OneBot 11 messaging gateway. It routes messages to the right app based on permissions for contacts and group members. Use the Orca sidebar to connect a bot, manage access and check delivery receipts.

**[Download for Windows x64](https://github.com/abworks-dev/onebot-fleet/releases/download/v0.8.0/OneBot-Fleet-Orca-v0.8.0-win-x64.zip)** · [Setup](documentation/install-orca.md) · [SHA-256](https://github.com/abworks-dev/onebot-fleet/releases/download/v0.8.0/OneBot-Fleet-Orca-v0.8.0-win-x64.sha256) · [v0.8.0](https://github.com/abworks-dev/onebot-fleet/releases/tag/v0.8.0)

Already running OneBot and want several apps to share connections? Start with the [standalone gateway](#standalone-gateway). Only one process should own an account pool. Avoid running the desktop plugin, a separate gateway or an embedded adapter against the same accounts at the same time.

## Get your first reply in Orca

Use Windows x64 with Orca 1.4.323 or later, at least 900 MB of free space and a working local bot. Use separate accounts for the administrator who starts the conversation and the bot that receives it. The installer sets up its own Python environment. No prior Python or Node.js installation is required.

1. **Install the plugin.** Extract the ZIP. In Orca’s plugin manager, select the `onebot-fleet` folder containing `orca-plugin.json`.
2. **Prepare the runtime.** Open **OneBot Fleet** in the right sidebar. Set up the administrator and review the software sources and worker permissions before setup.
3. **Add the bot account.** Select **添加账号** (Add account), set up the bot account and choose **创建并启动** (Create and start). Scan the QR code in the mobile app signed in to that account.
4. **Connect a bot.** Once the account is ready, select a bot under **连接到 Bot**. Save the settings and start the bridge.

Send “hello” to the bot account from the administrator account. Check for a single reply on the phone and an increased receipt count in the panel. If nothing arrives, [check the account, permissions and bot selection](documentation/install-orca.md#6-运行保护与排障).

> [!IMPORTANT]
> The local worker runs with the current Windows user’s permissions. NapCat is third-party software. You can supply a matching installation or offline package. Downloading the v4.18.42 community archive requires separate consent. The installer checks SHA-256, which does not establish an official signature. Review the [sources, permissions and offline options](documentation/install-orca.md#安装前准备) and check that the platform permits your connection method and automated replies. Unauthorized use can lead to account restrictions.

## Manage accounts and access

<table>
<tr>
<th width="26%">Accounts</th>
<th width="41%">Access rules</th>
<th width="33%">Group settings</th>
</tr>
<tr>
<td valign="top"><a href="assets/panel/pool.png"><img src="assets/panel/pool.png" alt="Three simulated accounts connected to a personal assistant" width="100%"></a></td>
<td valign="top"><a href="assets/panel/access.png"><img src="assets/panel/access.png" alt="Separate permissions for private contacts and the reading group" width="100%"></a></td>
<td valign="top"><a href="assets/panel/group.png"><img src="assets/panel/group.png" alt="A dedicated group bot with one approved member and separate sessions per member" width="100%"></a></td>
</tr>
</table>

The panel examples use offline test data, aliases for account and group identifiers, and simplified labels. In the reading group, only approved members can trigger the dedicated bot by mentioning it.

| Task | Where to look in Orca |
| --- | --- |
| Allow private messages | Only the administrator has access at first. Open **授权管理 → 授权联系人** and look up a contact by name to grant access |
| Enable a group | Under **授权群**, select a group, a dedicated bot with limited permissions and the allowed members. Only an actual @mention from an approved member triggers a reply |
| Choose a session mode | Continue one private session per contact or start fresh for every message. In groups, separate sessions by member or share one across the group |
| Edit ports or handle disconnects | Stop the bridge and the affected instance before changing existing ports. **运行保护** offers automatic recovery and desktop notifications. Rescanning the QR code requires manual confirmation |

## Standalone gateway

With an existing OneBot 11 forward WebSocket service, Orca Bot and Alma can subscribe to different routes on the same gateway. In the sample configuration, Orca handles private messages from one contact. Alma handles another contact’s private messages and approved mentions in a designated group. The gateway rejects events with no match or a tie for the highest priority.

From the repository root, use Python 3.12–3.14 and [uv](https://docs.astral.sh/uv/) to list commands without starting the gateway or signing in to any account.

```sh
uv sync --frozen --extra dev
uv run --frozen python -m onebot_fleet.gateway --help
```

Copy the [Windows](examples/gateway-v08.json) or [Linux / macOS](examples/posix/gateway-v08.json) example outside the repository. Set the state path, accounts and routes. Supply separate credentials using the [environment variable list](examples/gateway-v08.env.example). Follow the [gateway guide](documentation/gateway.md) to run `validate` before deciding whether to start `serve`.

| Integration | OneBot connection owner | Guide |
| --- | --- | --- |
| Orca desktop plugin | The plugin manages a local gateway | [Installation and troubleshooting](documentation/install-orca.md) |
| Orca Bot CLI and Alma | A standalone gateway with per-app permissions. The two adapters have been tested together offline | [Orca Bot](documentation/orca-bot.md) · [Alma](documentation/alma.md) |
| AstrBot | FleetCore embedded in a native platform adapter | [Stage the plugin](documentation/development.md#astrbot) · [Configure the platform](documentation/astrbot.md) |
| Hermes | A compatibility plugin in its own profile | [Deploy from source](documentation/development.md#hermes) |

## Messages and data

- **Structured plain text only.** The gateway does not handle images, audio or files. If an account goes offline, another account will not take over its private replies.
- **Check before resending.** A `sent` receipt with a `message_id` confirms the OneBot API acknowledged the send. It cannot tell you whether someone read it. Fleet does not retry `uncertain` sends automatically. Identical messages from the same person in the same chat within one second may be merged.
- **Local records and model access.** Login state, permissions and delivery records stay on the machine. Approved messages go to the selected bot, which may use an external model. Mask account and group identifiers and login QR codes before sharing screenshots. Keep tokens, logs, live configuration and databases private.

## Development and license

[Documentation index](documentation/README.md) · [Setup and tests](documentation/development.md) · [Architecture and reliability](documentation/architecture.md) · [Build the Orca plugin](tools/orca_installer/README.md)

The code is available under the [MIT license](LICENSE). External software and dependencies have their own terms. See the [third-party notices](THIRD_PARTY_NOTICES.md).
