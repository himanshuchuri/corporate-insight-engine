# Run on the cloud (single server, quickest way)

This puts the whole app on one Linux virtual machine: the FastAPI backend, the built React frontend, and nginx in front. It works on AWS EC2, Google Compute Engine, Azure, DigitalOcean or any Ubuntu VM. Filings are stored on the VM's disk (`IS_LOCAL=true`) and saved answers in SQLite, so no S3 or database is needed.

For a full production setup (ECS, S3, Postgres, Bedrock, WebSocket, sign-in), use [DEPLOY_AWS.md](DEPLOY_AWS.md) instead.

## 0. What you need

- A cloud account and an Ubuntu 22.04 or 24.04 VM, at least 2 vCPU and 4 GB RAM, 20 GB disk.
- Open inbound ports **22** (SSH), **80** and **443** in the VM's firewall or security group. Do not open 8000.
- Keys: `PINECONE_API_KEY`, `SEC_API_KEY`, and at least one of `GEMINI_API_KEY` or `ANTHROPIC_API_KEY`.
- Optional: a domain name pointing at the VM's public IP (needed for HTTPS).

## 1. Create the VM and connect

Create the VM in your cloud console, attach a public IP, then:

```bash
ssh -i <your-key>.pem ubuntu@<VM_PUBLIC_IP>
```

## 2. Install the tools

```bash
sudo apt update && sudo apt install -y git nginx python3.12 python3.12-venv python3-pip curl
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt install -y nodejs
```

If `python3.12` is not found on your image, use `python3 --version` and substitute it below (3.12 or higher is expected).

## 3. Get the code

```bash
cd ~
git clone https://github.com/Shardul-Khandekar/corporate-insight-engine.git
cd corporate-insight-engine
```

Or copy your local folder with `scp -r` or `rsync` (leave out `node_modules`, `.venv` and `.env`).

## 4. Configure environment variables

Create `.env` in the **project root** (never commit it):

```env
SEC_API_KEY=your-sec-api-key
PINECONE_API_KEY=your-pinecone-key
GEMINI_API_KEY=your-gemini-key
# ANTHROPIC_API_KEY=your-claude-key
CHAT_PROVIDER=gemini

IS_LOCAL=true

# The address people will use in the browser (no trailing slash)
CORS_ALLOWED_ORIGINS=http://<VM_PUBLIC_IP_OR_DOMAIN>
```

## 5. Backend

```bash
cd ~/corporate-insight-engine/backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Quick test (stop it with Ctrl+C):

```bash
uvicorn main:app --host 127.0.0.1 --port 8000
# in a second terminal:
curl http://127.0.0.1:8000/v1/health
```

Run it as a service so it survives logouts and reboots. Create `/etc/systemd/system/10k-backend.service`:

```ini
[Unit]
Description=10K Insight Engine backend
After=network.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/corporate-insight-engine/backend
ExecStart=/home/ubuntu/corporate-insight-engine/backend/.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000
Restart=always

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now 10k-backend
sudo systemctl status 10k-backend
```

## 6. Frontend

The backend address is baked in at build time. Use the same address as in step 4, with `/api` as the path that nginx forwards (step 7):

```bash
cd ~/corporate-insight-engine/frontend
npm install
VITE_API_URL=http://<VM_PUBLIC_IP_OR_DOMAIN>/api npm run build
sudo mkdir -p /var/www/10k
sudo cp -r dist/* /var/www/10k/
```

Rebuild and recopy whenever the address changes.

## 7. nginx

Create `/etc/nginx/sites-available/10k`:

```nginx
server {
    listen 80;
    server_name <VM_PUBLIC_IP_OR_DOMAIN>;

    root /var/www/10k;
    index index.html;

    location / {
        try_files $uri /index.html;
    }

    # Backend. The trailing slash strips the /api prefix.
    location /api/ {
        proxy_pass http://127.0.0.1:8000/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        # Chat answers stream, so do not buffer them
        proxy_buffering off;
        proxy_read_timeout 300s;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/10k /etc/nginx/sites-enabled/10k
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
```

## 8. Check it

- Open `http://<VM_PUBLIC_IP_OR_DOMAIN>` in a browser.
- `curl http://<VM_PUBLIC_IP_OR_DOMAIN>/api/v1/health` should return OK.
- Download and index a filing first (the chat answers only from indexed filings), for example:

```bash
curl -X POST http://127.0.0.1:8000/v1/download/10k \
  -H "Content-Type: application/json" \
  -d '{"ticker_symbol": "GOOGL", "year": 2023}'
```

## 9. HTTPS (recommended, needs a domain)

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d <DOMAIN>
```

Then change the address in `.env` (`CORS_ALLOWED_ORIGINS=https://<DOMAIN>`), restart with `sudo systemctl restart 10k-backend`, and rebuild the frontend with `VITE_API_URL=https://<DOMAIN>/api` (step 6).

## Updating later

```bash
cd ~/corporate-insight-engine && git pull
cd backend && source .venv/bin/activate && pip install -r requirements.txt && sudo systemctl restart 10k-backend
cd ../frontend && npm install && VITE_API_URL=https://<DOMAIN>/api npm run build && sudo cp -r dist/* /var/www/10k/
```

## Troubleshooting

| Problem | Check |
| :--- | :--- |
| Page loads but requests fail | Browser console for CORS errors: `CORS_ALLOWED_ORIGINS` must match the address in the address bar exactly, then restart the backend. |
| 502 Bad Gateway | `sudo systemctl status 10k-backend` and `journalctl -u 10k-backend -n 50`. |
| Chat answer appears all at once or hangs | `proxy_buffering off` and `proxy_read_timeout` in the nginx `/api/` block. |
| Chat says nothing found | No filings indexed yet; run the download step (step 8). |
| Cannot reach the site at all | Firewall or security group must allow ports 80 and 443. |
| Data lost after rebuilding the VM | Filings and answers live on the VM disk (`backend/data`, `shared/`). Back them up or move to S3 and Postgres (see DEPLOY_AWS.md). |

## Notes

- Sign-in is off in this setup (the `VITE_AUTH_*` and `AUTH_*` variables are empty), so anyone with the URL can use the chat and spend your AI quota. Restrict access with a firewall rule to your IP, nginx basic auth, or set up sign-in from DEPLOY_AWS.md section 9c.
- Never copy `.env` into an image or commit it.
