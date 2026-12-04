# LTSS.ai — Complete A-to-Z Deployment Guide

This guide walks you step-by-step through running **LTSS.ai** anywhere—from a complete beginner setting it up on a personal laptop (`localhost:8000`) to DevOps engineers deploying with Docker, Kubernetes (`Minikube` / `Kind` / `Docker Desktop`), or Cloud Platforms (**AWS**, **Google Cloud**, **Azure**).

---

## Architecture Comparison: Choose Your Deployment Path

| Deployment Option | Best For | Difficulty | Persistence | Estimated Setup Time |
| :--- | :--- | :--- | :--- | :--- |
| **1. Local Python (`run.sh`)** | Laptops, quick evaluation, offline dev | Beginner | Local `ltss_tool.db` | ~3 minutes |
| **2. Docker / Docker Compose** | Reproducible servers, teams, zero Python/FFmpeg hassle | Beginner–Intermediate | `./data/ltss_tool.db` volume | ~4 minutes |
| **3. Local Kubernetes (`k8s/`)** | Testing K8s clusters (`Minikube`, `Kind`, `Docker Desktop`) | Intermediate | `PersistentVolumeClaim` (`10Gi`) | ~5–8 minutes |
| **4. Cloud Platforms (EKS / GKE / AKS / VM)** | Team & Enterprise production hosting | Intermediate–Advanced | Managed Block/File PVC + HTTPS Ingress | ~15 minutes |

---

## Prerequisites Checklist (What You Need)

1. **Google Gemini API Key (Required for AI features):** Create a free or paid key in [Google AI Studio](https://aistudio.google.com/app/apikey).
2. **Git:** Installed (`git --version`) to clone the repository.
3. **For Local Python only:** Python `3.9+` (`3.11` recommended) and Google Chrome / Chromium (optional, used to render Mermaid diagrams into permanent PNGs inside PDF/DOCX exports).
4. **For Docker / Kubernetes:** Docker Desktop (or Docker Engine + Compose v2) and `kubectl`.

---

## Option 1: Local Non-Dockerized Setup (`http://localhost:8000`)

Follow these exact beginner-friendly steps on **macOS**, **Linux (Ubuntu/Debian)**, or **Windows**.

### Step 1: Clone the Repository
```bash
git clone https://github.com/leoxurDev/LTSS.ai.git
cd LTSS.ai
```

### Step 2: Automated Quick Start (macOS / Linux)
```bash
chmod +x run.sh
./run.sh
```
What `./run.sh` automatically does for you:
1. Creates a Python virtual environment (`./venv`) if it doesn't exist.
2. Installs all Python dependencies (`Django`, `imageio-ffmpeg`, `opencv-python-headless`, `fpdf2`, `python-docx`, `yt-dlp`, etc.).
3. Runs database migrations (`python manage.py migrate`).
4. Starts LTSS.ai on **`http://localhost:8000/`**.

### Step 2 (Manual Step-by-Step Alternative — macOS, Linux & Windows)

#### macOS / Linux:
```bash
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser   # Follow prompts to create your admin username & password
python manage.py runserver 0.0.0.0:8000
```

#### Windows (PowerShell):
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r requirements.txt
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver 0.0.0.0:8000
```

### Step 3: Verify in Your Browser
1. Open **`http://localhost:8000/`**.
2. If you didn't run `createsuperuser` in the terminal, LTSS.ai automatically sends you to **`http://localhost:8000/setup-superuser/`** so you can create your first administrator account right in the browser!
3. Click **`I Acknowledge & Proceed`** on the Technical Purpose Usage Advisory.
4. Go to **Settings & Roles** (`/settings/`), paste your **Google Gemini API Key**, click **Test AI Reachability & Speed**, choose the fastest model, and click **Save All Settings**.

> **Optional Headless Chart Export on Linux:** Install Chromium so PDF/DOCX exports embed rendered Mermaid diagrams (`sudo apt-get install -y chromium` or set `CHROME_BIN=/usr/bin/chromium`).

---

## Option 2: Docker & Docker Compose (Easiest Portable Setup)

The included [`Dockerfile`](../Dockerfile) bundles **Python 3.11 + FFmpeg + Chromium + Fonts + WhiteNoise + Gunicorn** with zero manual dependency setup on your host machine.

### Step 1: Prepare Environment File
```bash
git clone https://github.com/leoxurDev/LTSS.ai.git
cd LTSS.ai
cp .env.example .env
```
Open `.env` and set a strong `DJANGO_SECRET_KEY`:
```dotenv
DJANGO_SECRET_KEY=replace-with-random-50-char-secret
DJANGO_DEBUG=false
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
LTSS_DB_PATH=/app/data/ltss_tool.db
GEMINI_API_KEY=your_optional_key_or_set_in_ui
```

### Step 2: Launch with Docker Compose
```bash
docker compose up -d --build
```
Check container health:
```bash
docker compose ps
docker compose logs -f ltss-ai
```
Create your Superuser cleanly inside the running container (or visit `/setup-superuser/` in browser):
```bash
docker compose exec ltss-ai python manage.py createsuperuser
```
Open **`http://localhost:8000/`**! Your database & compressed videos persist safely on your host at `./data/ltss_tool.db`.

### Pure `docker build` / `docker run` (Without Compose)
```bash
docker build -t ltss-ai:latest .
mkdir -p ./data
docker run -d \
  --name ltss-ai \
  -p 8000:8000 \
  -e DJANGO_SECRET_KEY="replace-with-strong-random-key" \
  -e DJANGO_DEBUG="false" \
  -v "$(pwd)/data:/app/data" \
  ltss-ai:latest
```

---

## Option 3: Local Kubernetes Cluster (Minikube / Kind / Docker Desktop)

LTSS.ai includes production-structured Kubernetes manifests in [`k8s/`](../k8s/) using **Kustomize** (`kubectl apply -k k8s/`).

> **Important Note on SQLite PVC:** [`k8s/deployment.yaml`](../k8s/deployment.yaml) sets `replicas: 1` and `strategy: Recreate` with a `10Gi` `ReadWriteOnce` PersistentVolumeClaim (`ltss-data-pvc`) mounted at `/app/data` so compressed video blobs and SQLite writes never collide across pods.

### Step 1: Build the Image & Load It into Your Local Cluster

- **If using Docker Desktop Kubernetes:**
  ```bash
  docker build -t ltss-ai:latest .
  ```
- **If using Minikube:**
  ```bash
  minikube start --cpus=4 --memory=4096
  eval $(minikube docker-env)
  docker build -t ltss-ai:latest .
  ```
- **If using Kind:**
  ```bash
  kind create cluster --name ltss
  docker build -t ltss-ai:latest .
  kind load docker-image ltss-ai:latest --name ltss
  ```

### Step 2: Create Kubernetes Secret (Recommended)
```bash
kubectl create namespace ltss-ai --dry-run=client -o yaml | kubectl apply -f -
kubectl create secret generic ltss-secret \
  --namespace ltss-ai \
  --from-literal=DJANGO_SECRET_KEY="$(openssl rand -hex 32)" \
  --from-literal=GEMINI_API_KEY=""
```

### Step 3: Deploy All Manifests via Kustomize
```bash
kubectl apply -k k8s/
kubectl -n ltss-ai rollout status deployment/ltss-ai
kubectl -n ltss-ai get pods,svc,pvc
```

### Step 4: Access on `http://localhost:8000`
Forward the Kubernetes Service cleanly to localhost:
```bash
kubectl -n ltss-ai port-forward svc/ltss-ai 8000:80
```
Open **`http://localhost:8000/`** (and create your Superuser at `/setup-superuser/` or via `kubectl -n ltss-ai exec -it deploy/ltss-ai -- python manage.py createsuperuser`).

---

## Option 4: Cloud Platform Deployments (AWS, GCP, Azure & Linux VMs)

### A. Single Cloud VM (AWS EC2 / GCP Compute Engine / Azure VM / DigitalOcean Droplet)
Recommended VM size: **2 vCPU / 4 GB RAM** (for FFmpeg video compression + headless Chromium chart exports).

1. SSH into your Ubuntu 22.04+ server and install Docker + Compose:
   ```bash
   sudo apt-get update && sudo apt-get install -y docker.io docker-compose-plugin nginx certbot python3-certbot-nginx
   git clone https://github.com/leoxurDev/LTSS.ai.git && cd LTSS.ai
   cp .env.example .env
   ```
2. Edit `.env` with `DJANGO_DEBUG=false`, a strong `DJANGO_SECRET_KEY`, and `DJANGO_ALLOWED_HOSTS=ltss.yourdomain.com`.
3. Start LTSS.ai (`docker compose up -d --build`).
4. Configure NGINX reverse proxy (`/etc/nginx/sites-available/ltss`) allowing 512MB video uploads and long AI generation timeouts:
   ```nginx
   server {
       server_name ltss.yourdomain.com;
       client_max_body_size 512M;

       location / {
           proxy_pass http://127.0.0.1:8000;
           proxy_set_header Host $host;
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
           proxy_set_header X-Forwarded-Proto $scheme;
           proxy_read_timeout 360s;
           proxy_send_timeout 360s;
       }
   }
   ```
5. Enable HTTPS in one command: `sudo certbot --nginx -d ltss.yourdomain.com`.

### B. Managed Cloud Kubernetes (AWS EKS, Google GKE, Azure AKS)
1. Push your built Docker image to your container registry (**ECR**, **Artifact Registry**, or **ACR**):
   ```bash
   docker build -t <YOUR_REGISTRY>/ltss-ai:v3.1.0 .
   docker push <YOUR_REGISTRY>/ltss-ai:v3.1.0
   ```
2. Update `image:` and `imagePullPolicy: Always` in [`k8s/deployment.yaml`](../k8s/deployment.yaml).
3. Update `host:` in [`k8s/ingress.yaml`](../k8s/ingress.yaml) (and verify your StorageClass supports dynamic RWO PVCs, e.g., `gp3` on EKS or `standard-rwo` on GKE).
4. Apply:
   ```bash
   kubectl apply -k k8s/
   kubectl apply -f k8s/ingress.yaml
   ```

---

## Backup, Upgrade & Troubleshooting

### Back Up Your Entire Knowledge Base (1 File!)
Because videos, WebP keyframes, documents, chat threads, and settings all live inside SQLite:
```bash
# Local
cp ltss_tool.db backups/ltss_tool_$(date +%F).db

# Docker Compose
cp data/ltss_tool.db backups/ltss_tool_$(date +%F).db

# Kubernetes
kubectl -n ltss-ai cp deploy/ltss-ai:/app/data/ltss_tool.db ./ltss_tool_backup.db
```

### Common Troubleshooting
- **Port `8000` already in use:** Start on another port via `./venv/bin/python manage.py runserver 0.0.0.0:8080` or change `"8080:8000"` in `docker-compose.yml`.
- **Video download from YouTube / external URL fails:** Run `./venv/bin/pip install -U yt-dlp` or upload the MP4 file directly using **Local File Upload**.
- **Exported PDFs show Mermaid code instead of PNG diagrams:** Verify Chrome/Chromium is installed (`CHROME_BIN`) and test inside Django shell: `from core.services.chart_renderer import _resolve_chrome_bin; print(_resolve_chrome_bin())`.
- **Gemini 429 quota exceeded / slow generation:** Open `/settings/`, click **Test AI Reachability & Speed**, select `gemini-flash-lite-latest` or the fastest reachable model, and click **Save All Settings**.
