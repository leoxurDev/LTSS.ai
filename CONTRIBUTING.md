# Contributing to LTSS.ai

Thank you for helping improve **LTSS.ai**!

## Development Setup (Local)
```bash
git clone https://github.com/leoxurDev/LTSS.ai.git
cd LTSS.ai
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
./venv/bin/python manage.py migrate
./venv/bin/python manage.py createsuperuser
./venv/bin/python manage.py runserver 0.0.0.0:8000
```

## Running Tests & Checks Before Every PR
```bash
./venv/bin/python manage.py check
./venv/bin/python manage.py test core --verbosity=2
```

## Guidelines
1. **Zero Secret Leaks:** Never commit `.db`, `.env`, API keys, or SMTP credentials.
2. **Strict Grounding:** AI prompts in `app/services/gemini_service.py` must avoid hallucinating tools or architectures not present in source media/transcripts and maintain Layman-to-Expert clarity.
3. **Self-Contained Assets:** Keep frontend vendor libraries under `static/vendor/` and `static/js/` so LTSS.ai continues running cleanly offline or behind restricted firewalls.
4. **Mermaid Safety:** Any Mermaid change must pass [`app/services/mermaid_service.py`](app/services/mermaid_service.py) and headless Chrome PNG rendering in [`core/services/chart_renderer.py`](core/services/chart_renderer.py).
