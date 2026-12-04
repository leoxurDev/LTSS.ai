# Security Policy

## Core Security Architecture
- **No Hardcoded / Demo Accounts:** LTSS.ai creates zero default logins. On fresh boot, superusers must be initialized via `/setup-superuser/` or `python manage.py createsuperuser`.
- **RBAC Permissions (`core/permissions.py`):** Five scoped roles (`admin`, `lead`, `sre`, `sme`, `readonly`) govern workspace editing, AI triggers, assessment answer keys, and Django Admin access.
- **Technical-Purpose Gate:** Authenticated sessions enforce an explicit Technical Purpose & Usage Advisory acknowledgement (`#techPurposeAckModal`) to discourage off-topic or sensitive PII/credential uploads.
- **Secret Handling:** `SystemSetting` secrets (`gemini_api_key`, `smtp_password`) are stored masked in UI inputs (`AIza••••`) and admin tables.

## Production Recommendations
- Always set a strong random `DJANGO_SECRET_KEY` and set `DJANGO_DEBUG=false` in production (`.env` / Kubernetes `Secret`).
- Restrict `DJANGO_ALLOWED_HOSTS` to your exact domain names.
- Terminate TLS (HTTPS) at your load balancer or NGINX/Caddy Ingress before exposing LTSS.ai on the internet.
- Back up `/app/data/ltss_tool.db` regularly and never commit `ltss_tool.db` or `.env` files to Git.
