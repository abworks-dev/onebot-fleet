# References and dependencies

OneBot Fleet implements a OneBot 11 gateway, host adapters and an Orca plugin.
No third-party QQ client or NapCat executable is distributed in the source or plugin archive.
The Windows installer can separately download embedded CPython, aiohttp and its
dependencies, and an explicitly approved community archive of NapCat.
See [the download manifest](orca_plugin_onebot_fleet/downloads.json) for sources and digests.
Third-party programs retain their respective licenses and terms.

Interface/compatibility references inspected during development:
- NousResearch/hermes-agent: native platform registration, adapter ABC, source/event/session contracts.
- ii999/hermes-napcat (MIT, Copyright (c) 2026 ii999): community adapter reference and previously observed compatibility pitfalls. No engagement, tool policy, media, or transport implementation is vendored here.
- OneBot 11 protocol and NapCatQQ: external QQ transport, not included with this plugin.

No QQ client, credentials, live account identifiers, Hermes installation, model
provider configuration, runtime databases, or reference repository copies are
included. GitHub repository ownership does not imply endorsement by these projects.
