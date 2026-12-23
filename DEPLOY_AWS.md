# Deploying to AWS (how-to)

Target setup: React frontend on ECS (or S3 + CloudFront), FastAPI backend on ECS Fargate, filings in S3, answers in a database, AI through Amazon Bedrock, chat over an API Gateway WebSocket, vectors in Pinecone.

> **Read this first.** The repo runs locally today. Steps marked **[CODE]** need code that does not exist yet (see "Code changes to make first"). Steps marked **[AWS]** are infrastructure you can do now. Replace every `<PLACEHOLDER>`.

```
Browser ─▶ CloudFront + S3  (or nginx on ECS)
Browser ─WebSocket─▶ API Gateway ─▶ route Lambda ─▶ SQS ─▶ chat worker ─▶ Bedrock + Pinecone
                                                              └─ post_to_connection (events)
Browser ─HTTPS─▶ ALB ─▶ FastAPI on ECS Fargate ─▶ S3 (PDFs), Postgres (answers), Pinecone
```

## 0. What you need

- An AWS account, the AWS CLI (`aws configure`), and Docker.
- A region where your Bedrock model is offered (examples use `us-east-1`).
- Your Pinecone and SEC API keys. (Gemini/Claude keys are optional once Bedrock works.)

## 1. Code changes to make first

| # | Change | Why |
| :-: | :--- | :--- |
| 1 | **[CODE]** Add a `bedrock` provider in `chat.py` using `converse_stream` with the same tool, prompt and `[S#]` tags | AI runs on Bedrock with the task's IAM role, no API key |
| 2 | **[CODE]** Replace SQLite in `answer_store.py` with Postgres (keep `find`, `save`, `most_asked`) | Files inside a container are lost on every deploy and not shared between tasks |
| 3 | **[CODE]** WebSocket chat: a route Lambda that queues the job, and a worker that runs `chat.answer()` and sends each event with `post_to_connection` (batch text, about one message per 50-100 ms) | API Gateway has no streaming HTTP response and routes time out after 29 seconds |
| 4 | **[CODE]** Frontend: replace `fetch` streaming in `chatApi.js` with a `WebSocket`, add ping and reconnect, and read `VITE_API_URL` / `VITE_WS_URL` instead of `http://127.0.0.1:8000` (also in `DownloadFiling.jsx`) | Cloud URLs differ from local |
| 5 | **[CODE]** Turn `/v1/download/10k` into a job: return a job id, process in a worker, report status over the WebSocket | The work can pass the 29-second limit |
| 6 | **[CODE]** Move the bucket name from `config/config.json` into an environment variable | It is still `your-s3-bucket-name` |
| 7 | **[CODE]** Create the Pinecone client lazily instead of at import | The app should start and pass health checks even if Pinecone is slow |
| 8 | **[CODE]** Restrict CORS to your frontend domain and add a JWT/Cognito authorizer on `$connect` | Every question costs money |

Do not copy `.env` into any image. `load_dotenv(override=True)` in `pineconde_vector_db.py` and `sec_api_download10k.py` would let a baked-in `.env` override the real settings.

## 2. [AWS] S3 bucket for filings

```bash
aws s3api create-bucket --bucket <BUCKET> --region us-east-1
aws s3api put-public-access-block --bucket <BUCKET> \
  --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
```

The PDF viewer opens presigned links from the browser, so allow your frontend origin (`cors.json`):

```json
{"CORSRules": [{"AllowedOrigins": ["https://<FRONTEND_DOMAIN>"], "AllowedMethods": ["GET"], "AllowedHeaders": ["*"], "MaxAgeSeconds": 3000}]}
```
```bash
aws s3api put-bucket-cors --bucket <BUCKET> --cors-configuration file://cors.json
```

Backend settings: `IS_LOCAL=false`, `S3_BUCKET=<BUCKET>`, `AWS_REGION=us-east-1`. PDFs are stored under `Downloads/10K/`.

## 3. [AWS] Database for saved answers

Create an RDS or Aurora PostgreSQL instance in private subnets. Allow port 5432 only from the backend's security group. Store the connection string in Secrets Manager (next step). **[CODE]** step 2 creates the `answers` table from the same columns the SQLite version uses.

## 4. [AWS] Secrets

```bash
aws secretsmanager create-secret --name 10k/pinecone --secret-string '<PINECONE_API_KEY>'
aws secretsmanager create-secret --name 10k/sec       --secret-string '<SEC_API_KEY>'
aws secretsmanager create-secret --name 10k/database  --secret-string '<POSTGRES_URL>'
```

## 5. [AWS] Bedrock access

In the Bedrock console, open **Model access** and enable the model you will use. Note its ID, or its inference-profile ID (for example one starting `us.`). Set it as `BEDROCK_MODEL` on the backend and the worker.

## 6. [AWS] IAM roles

The ECS **task role** (and the chat worker's role) needs:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"], "Resource": "*"},
    {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject", "s3:ListBucket"],
     "Resource": ["arn:aws:s3:::<BUCKET>", "arn:aws:s3:::<BUCKET>/Downloads/10K/*"]},
    {"Effect": "Allow", "Action": "secretsmanager:GetSecretValue", "Resource": "arn:aws:secretsmanager:<REGION>:<ACCOUNT_ID>:secret:10k/*"},
    {"Effect": "Allow", "Action": "execute-api:ManageConnections", "Resource": "arn:aws:execute-api:<REGION>:<ACCOUNT_ID>:<API_ID>/*/POST/@connections/*"}
  ]
}
```

Narrow the Bedrock `Resource` to your model once it works. The task **execution** role needs the standard ECS policy plus read access to the secrets, so ECS can inject them.

## 7. Backend image and ECS service

`backend/Dockerfile` (run uvicorn from inside `backend/`, because the imports are flat):

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

`backend/.dockerignore`:
```
.env
.venv
__pycache__
.pytest_cache
data
tests
```

Build and push:
```bash
aws ecr create-repository --repository-name 10k-backend
aws ecr get-login-password | docker login --username AWS --password-stdin <ACCOUNT_ID>.dkr.ecr.<REGION>.amazonaws.com
docker build -t <ACCOUNT_ID>.dkr.ecr.<REGION>.amazonaws.com/10k-backend:latest backend
docker push <ACCOUNT_ID>.dkr.ecr.<REGION>.amazonaws.com/10k-backend:latest
```

Then in ECS:
1. Create a Fargate cluster, a task definition (1 vCPU / 2 GB to start) and a service with an Application Load Balancer.
2. Task definition: set the task role from step 6, inject the secrets, and set these plain variables:

```
IS_LOCAL=false
S3_BUCKET=<BUCKET>
AWS_REGION=<REGION>
CHAT_PROVIDER=bedrock
BEDROCK_MODEL=<MODEL_ID>
MAX_SEARCH_ROUNDS=5
PASSAGES_PER_SEARCH=8
SIMILAR_QUESTION_MIN_SCORE=0.6
```
3. Target group health check: `GET /v1/health` on port 8000.
4. Put the tasks in subnets with a route to the internet (a NAT gateway) so they can reach Pinecone and the SEC API.
5. Put HTTPS on the ALB with an ACM certificate.

## 8. Frontend

Build with your real URLs (these are baked in at build time):

```bash
cd frontend
VITE_API_URL=https://api.<DOMAIN> VITE_WS_URL=wss://ws.<DOMAIN> npm run build
```

- **Simplest:** upload `dist/` to an S3 bucket behind CloudFront (default object `index.html`, send 404 to `index.html`).
- **On ECS as you planned:** use a two-stage Dockerfile (Node build, then nginx serving `dist/` with a fallback to `index.html`), push it to ECR as `10k-frontend`, and run it as a second ECS service behind the ALB.

## 9. WebSocket API

```bash
aws apigatewayv2 create-api --name 10k-chat --protocol-type WEBSOCKET \
  --route-selection-expression '$request.body.action'
```

1. Create three routes: `$connect`, `$disconnect` and `chat`. Point each at a small Lambda integration. Add a JWT/Lambda authorizer on `$connect`.
2. The `chat` Lambda must not do the work. It validates the message, puts `{connectionId, requestId, messages, provider}` on an SQS queue, and returns at once.
3. The **chat worker** (Lambda with a 15-minute limit, or an ECS service) reads the queue, runs `chat.answer()`, and sends each event to the browser with the management API. The endpoint is `https://<API_ID>.execute-api.<REGION>.amazonaws.com/<STAGE>`:

```python
client = boto3.client("apigatewaymanagementapi", endpoint_url=ENDPOINT)
client.post_to_connection(ConnectionId=connection_id, Data=json.dumps(event).encode())
```
4. If posting says the connection is gone, stop the answer. Treat a `cancel` message the same way.
5. Create a stage (for example `prod`) and deploy. Map a custom domain (`ws.<DOMAIN>`) if you want a clean URL.

Limits to design around: 128 KB per message, 10 minutes idle, 2 hours per connection, and 29 seconds for a route handler.

## 10. Check it works

1. `curl https://api.<DOMAIN>/v1/health` returns `{"status":"ok", ...}`.
2. Download a filing from the UI. Confirm the PDF appears in `s3://<BUCKET>/Downloads/10K/` and its chunks appear in Pinecone.
3. Ask a question in the chat. You should see the "Searching ..." status, streamed text, then page links that open the PDF from S3.
4. Ask the same question again. It should return instantly (saved answer) and the popular-question buttons should list it.
5. Check CloudWatch logs for Bedrock throttling or access errors.

## 11. Costs and clean-up

- Steady costs: Fargate tasks, the ALB, NAT gateway, RDS, and Pinecone. Per use: Bedrock tokens, WebSocket messages and connection minutes.
- Set a billing alarm and a rate limit before sharing the URL.
- To remove everything: delete the ECS services, ALB, API Gateway, RDS instance, NAT gateway, then empty and delete the S3 bucket and ECR repositories.

## Common problems

| Symptom | Likely cause |
| :--- | :--- |
| Chat says access denied for the model | Model access not enabled in Bedrock, wrong region, or the task role lacks `bedrock:InvokeModelWithResponseStream` |
| Backend restarts at launch | Missing `PINECONE_API_KEY` secret, or no route to the internet (NAT) |
| PDF viewer is blank | S3 bucket CORS missing your frontend origin, or the presigned link expired (1 hour) |
| Answers cut off partway | Worker timeout, or the connection hit the 10-minute idle or 2-hour limit |
| Frontend calls `127.0.0.1` | The frontend was built without `VITE_API_URL` / `VITE_WS_URL` |
| Saved answers vanish after a deploy | Still using SQLite inside the container |
