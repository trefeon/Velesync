# Security Policy

## Scope and Deployment Assumptions

Velesync is designed as a self-hosted lab and local-network IoT telemetry stack. By default:

- `infra/mosquitto.conf` enables `allow_anonymous true` for local lab testing. Before exposing port `1883` beyond a trusted LAN, configure Mosquitto password authentication and TLS listeners.
- `backend/main.py` does not enforce API authentication on `/api/telemetry` or `/api/command`. Run behind a private network (VPN/Tailscale) or place authentication in `infra/nginx.conf` when deploying outside localhost.
- Never commit real Wi-Fi credentials into `firmware/config.h`. Keep real SSIDs and passwords out of version control.

## Reporting a Vulnerability

Please open a private security advisory through GitHub Security Advisories on this repository or contact the maintainer via GitHub profile links. Do not post live credentials or exploit details in public issues.
