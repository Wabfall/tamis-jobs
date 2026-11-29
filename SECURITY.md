# Security

Please do not report a vulnerability in a public issue. Use GitHub's
**private vulnerability reporting** (Security tab → Report a vulnerability)
on this repository. You will get an answer within a week.

The board holds personal data (profiles, applications, emails read from
Gmail): it only listens on loopback, and must be exposed through a reverse
proxy with HTTPS. Never commit `.env`, `config.yml` or `config/profile.yaml`.
