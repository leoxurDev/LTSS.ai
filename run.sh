#!/usr/bin/env bash
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

# Check if venv exists
if [ ! -d "venv" ]; then
    echo "Creating virtual environment..."
    python3 -m venv venv
    ./venv/bin/pip install -r requirements.txt
fi

echo "=========================================================="
echo " Starting LTSS Multimodal Documentation & SOP Tool"
echo " Access URL: http://localhost:8000"
echo " Default Login:"
echo "   Username: admin"
echo "   Password: admin123"
echo "=========================================================="

./venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000 --reload
