#!/usr/bin/env bash
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

if [ ! -d "venv" ]; then
    echo "Creating virtual environment..."
    python3 -m venv venv
    ./venv/bin/pip install -r requirements.txt
fi

./venv/bin/python manage.py migrate --noinput

echo "=========================================================="
echo " Starting LTSS.ai (Django Minimal Glass Platform)"
echo " Access URL:   http://localhost:8000/"
echo " Django Admin: http://localhost:8000/admin/"
echo " Create Superuser via: ./venv/bin/python manage.py createsuperuser"
echo " Or initialize on first launch at http://localhost:8000/setup-superuser/"
echo "=========================================================="

./venv/bin/python manage.py runserver 0.0.0.0:8000
