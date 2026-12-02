# Security

## Reporting a problem

Report a security problem privately. On the repository page, open **Security**, then **Report a vulnerability**. Please do not open a public issue for it.

Say what you did, what happened and which version or commit you used.

## What Métis touches on your computer

Métis runs on your computer and serves its pages only to that computer, at `127.0.0.1`.

- **Sign-ins.** Métis uses your existing Claude Code sign-in and keeps its ChatGPT session in the operating system's keyring. It stores no passwords or API keys in the project folder.
- **Your SEC contact.** The name and email you enter are saved in `settings.json` in the project folder and sent only to `sec.gov`. Git ignores that file.
- **Reports.** Each report and its sources are saved under `runs/`. Git ignores that folder.
- **Web pages.** Research agents read public web pages through a fetcher that refuses private and local network addresses, including on a redirect. The text of a page is treated as material to quote, not as instructions.
