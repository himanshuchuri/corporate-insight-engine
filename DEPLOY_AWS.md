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
| 1 | ✅ **Done:** the `bedrock` provider in `chat.py` (Converse API, same tool, prompt and `[S#]` tags). Set `BEDROCK_MODEL` to turn it on. It stays off while `IS_LOCAL=true`, so set `IS_LOCAL=false` in the cloud | AI runs on Bedrock with the task's IAM role, no API key |
| 2 | ✅ **Done:** `answer_store.py` uses PostgreSQL when `DATABASE_URL` is set (and SQLite when it isn't). The table is created on first use | Files inside a container are lost on every deploy and not shared between tasks |
| 3 | ✅ **Done:** WebSocket chat. `lambda_handlers.route_handler` queues the job and `lambda_handlers.worker_handler` runs `chat.answer()` and sends each event with `post_to_connection` (text batched about every 75 ms). The frontend uses it when `VITE_WS_URL` is set | API Gateway has no streaming HTTP response and routes time out after 29 seconds |
| 4 | ✅ **Done:** the frontend reads `VITE_API_URL` / `VITE_WS_URL` (`src/config.js`) and `chatApi.js` streams over a WebSocket when `VITE_WS_URL` is set (one connection per question, so no ping or reconnect is needed) | Cloud URLs differ from local |
| 5 | ✅ **Done:** `POST /v1/download/10k` returns `202` and a job id (`backend/jobs.py`). With `DOWNLOAD_QUEUE_URL` set the job goes to SQS and `lambda_handlers.download_worker_handler` runs it. The page polls `GET /v1/jobs/{id}` (polling replaced the WebSocket push, because the download page has no open connection) | The work can pass the 29-second limit |
| 6 | **[CODE]** Move the bucket name from `config/config.json` into an environment variable | It is still `your-s3-bucket-name` |
| 7 | ✅ **Done:** Pinecone is contacted on first use, not at import (`get_index()`). The app starts and `/v1/health` passes even if Pinecone is slow or the key is wrong; searches then report the problem | The app should start and pass health checks even if Pinecone is slow |
| 8 | ✅ **Sign-in done:** a Cognito/OIDC token is required for the chat. The WebSocket uses a Lambda authorizer on `$connect` and `POST /v1/chat` checks the same token (section 9c). Downloads, jobs and the filing list use the same check. ✅ **CORS is locked** to `CORS_ALLOWED_ORIGINS` (below). **Still to do [CODE]:** per-user rate limits | Every question costs money |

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

Create an RDS or Aurora PostgreSQL instance in private subnets. Allow port 5432 only from the backend's security group. Store the connection string in Secrets Manager (next step) and inject it into the task as `DATABASE_URL`. Use the form `postgresql://<USER>:<PASSWORD>@<HOST>:5432/<DB>?sslmode=require`, and URL-encode special characters in the password. The backend creates the `answers` table the first time it runs. To bring answers from your laptop, run `DATABASE_URL=... python -m scripts.migrate_answers` once from a machine that can reach the database.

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
CORS_ALLOWED_ORIGINS=https://<FRONTEND_DOMAIN>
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

The handlers are already written (`backend/lambda_handlers.py`). Build one image for both Lambdas:

```bash
aws ecr create-repository --repository-name 10k-chat-lambda
docker build -f backend/Dockerfile.lambda -t <ACCOUNT_ID>.dkr.ecr.<REGION>.amazonaws.com/10k-chat-lambda:latest backend
docker push <ACCOUNT_ID>.dkr.ecr.<REGION>.amazonaws.com/10k-chat-lambda:latest
```

1. **Queue.** Create an SQS standard queue `10k-chat-jobs`. Set its **visibility timeout to at least 15 minutes** (the worker's limit) and a message retention of a few minutes (an old question is useless). No dead-letter retries are needed.
2. **Route Lambda** `10k-chat-route`: image above, command `lambda_handlers.route_handler`, 256 MB, 10 seconds. Environment: `CHAT_QUEUE_URL=<queue url>`. Its role needs `sqs:SendMessage` on the queue and `execute-api:ManageConnections` on the API (for error replies).
3. **Worker Lambda** `10k-chat-worker`: same image, command `lambda_handlers.worker_handler`, 1024 MB, **15 minutes**. Environment: the backend's variables from step 7 (`IS_LOCAL=false`, `S3_BUCKET`, `DATABASE_URL`, `BEDROCK_MODEL`, ...) and the secrets. Put it in the same VPC subnets as the database (and route through the NAT gateway for Pinecone). Its role needs the step 6 policy plus the SQS read actions. Add an SQS trigger with **batch size 1** and "report batch item failures" on. Set reserved concurrency to cap how many answers run at once (and what they cost).
4. **API.** Create the API as shown above, then three routes: `$connect`, `$disconnect` and `$default` (or `chat`, `cancel`, `ping` if you prefer named routes), all pointing at `10k-chat-route` through Lambda proxy integrations. Allow API Gateway to invoke the function. Add a JWT/Lambda authorizer on `$connect` when you add auth.
5. Create a stage (for example `prod`) and deploy. The frontend's `VITE_WS_URL` is `wss://<API_ID>.execute-api.<REGION>.amazonaws.com/prod`, or your custom domain `wss://ws.<DOMAIN>`. With a custom domain, set `WS_MANAGEMENT_ENDPOINT=https://<API_ID>.execute-api.<REGION>.amazonaws.com/<STAGE>` on the route Lambda, because messages must be sent to the API's own address, not the custom one. Without a custom domain the handler builds that address itself.
6. If sending says the connection is gone, the worker stops the answer. A `cancel` from the browser can't reach a running worker (nothing is shared between them), so the page ignores the rest of that answer and the worker finishes or stops when it finds the connection closed.

Limits to design around: 128 KB per message, 10 minutes idle, 2 hours per connection, and 29 seconds for a route handler. The page opens one connection per question, so the idle and 2-hour limits don't come up. Chat history is capped at 20 messages by the page, which keeps each question well under 128 KB.

## 9c. Sign-in (Cognito)

Without this, the chat refuses everyone in the cloud (`IS_LOCAL=false` with no `AUTH_ISSUER` is a deliberate lock-out). Create the users and the login page:

```bash
# 1. A user pool where only you add users (no public sign-up)
aws cognito-idp create-user-pool --pool-name 10k-users \
  --username-attributes email --auto-verified-attributes email \
  --admin-create-user-config AllowAdminCreateUserOnly=true
# note the pool id from the output: <POOL_ID> (looks like us-east-1_AbCdEf123)

# 2. The hosted login page address
aws cognito-idp create-user-pool-domain --user-pool-id <POOL_ID> --domain <UNIQUE_PREFIX>

# 3. The app client for the website (public: no secret)
aws cognito-idp create-user-pool-client --user-pool-id <POOL_ID> --client-name 10k-web \
  --no-generate-secret --explicit-auth-flows ALLOW_REFRESH_TOKEN_AUTH \
  --supported-identity-providers COGNITO \
  --allowed-o-auth-flows code --allowed-o-auth-flows-user-pool-client \
  --allowed-o-auth-scopes openid email \
  --callback-urls https://<FRONTEND_DOMAIN>/ http://localhost:5173/ \
  --logout-urls https://<FRONTEND_DOMAIN>/ http://localhost:5173/
# note the ClientId: <CLIENT_ID>

# 4. Add a user (they get a temporary password by email)
aws cognito-idp admin-create-user --user-pool-id <POOL_ID> --username someone@example.com \
  --user-attributes Name=email,Value=someone@example.com Name=email_verified,Value=true
```

Then use these values:

| Where | Setting |
| :--- | :--- |
| Backend ECS task (chat, downloads, jobs and the filing list all check tokens) and every Lambda that does. The task and the **authorizer Lambda** also need `CORS_ALLOWED_ORIGINS=https://<FRONTEND_DOMAIN>` (the authorizer checks the page's origin) | `AUTH_ISSUER=https://cognito-idp.<REGION>.amazonaws.com/<POOL_ID>` and `AUTH_CLIENT_ID=<CLIENT_ID>` |
| Frontend build | `VITE_AUTH_DOMAIN=https://<UNIQUE_PREFIX>.auth.<REGION>.amazoncognito.com` and `VITE_AUTH_CLIENT_ID=<CLIENT_ID>` |

**Authorizer Lambda** `10k-ws-authorizer`: the same image as the chat Lambdas, command `lambda_handlers.authorizer_handler`, 256 MB, 10 seconds, environment `AUTH_ISSUER`, `AUTH_CLIENT_ID` and `IS_LOCAL=false`. Do **not** put it in the VPC: it must reach Cognito's public key address, and it needs nothing else. Then attach it to the WebSocket API's `$connect` route:

```bash
aws apigatewayv2 create-authorizer --api-id <API_ID> --name 10k-ws-authorizer \
  --authorizer-type REQUEST \
  --authorizer-uri arn:aws:apigateway:<REGION>:lambda:path/2015-03-31/functions/<AUTHORIZER_LAMBDA_ARN>/invocations \
  --identity-source 'route.request.querystring.token'
aws apigatewayv2 update-route --api-id <API_ID> --route-id <CONNECT_ROUTE_ID> \
  --authorization-type CUSTOM --authorizer-id <AUTHORIZER_ID>
aws lambda add-permission --function-name 10k-ws-authorizer --statement-id apigw-authorizer \
  --action lambda:InvokeFunction --principal apigateway.amazonaws.com \
  --source-arn "arn:aws:execute-api:<REGION>:<ACCOUNT_ID>:<API_ID>/authorizers/<AUTHORIZER_ID>"
```
Redeploy the stage afterwards. The browser sends its token as `?token=...`, which API Gateway uses to check and cache the answer. The chat route Lambda passes the user's id along in the queue message, and the worker logs it.

Notes: a token can appear in access logs because it is in the address, so don't log full query strings. The hosted login page also needs your frontend's address in the app client's callback and sign-out URLs, exactly (including the trailing slash).

## 9b. Download jobs (queue and worker)

The API only creates a job row and returns. The slow part (SEC PDF, chunking, Pinecone) runs in a worker. The code is done; create the infrastructure:

1. **Queue.** Create an SQS standard queue `10k-download-jobs`. Visibility timeout **at least 15 minutes**, retention a few hours.
2. **Worker Lambda** `10k-download-worker`: the same image as the chat Lambdas (`backend/Dockerfile.lambda`), command `lambda_handlers.download_worker_handler`, 2048 MB, **15 minutes**. Give it the backend's variables (`IS_LOCAL=false`, `S3_BUCKET`, `AWS_REGION`, `DATABASE_URL`) and the Pinecone and SEC secrets. Put it in the database's VPC subnets, with a NAT gateway for the SEC and Pinecone. Its role needs the step 6 S3 and secrets permissions plus the SQS read actions. Add the queue as a trigger with **batch size 1** and a low reserved concurrency (2 to 4) to cap parallel downloads and SEC rate-limit trouble.
3. **API service.** Add `DOWNLOAD_QUEUE_URL=<queue url>` to the ECS task and allow `sqs:SendMessage` on the queue in its task role.
4. A very large filing can pass 15 minutes. If that happens, run the same `jobs.run_job(job_id)` from an ECS task instead of a Lambda.

How it behaves: the job states are `queued`, `running`, `succeeded`, `partial` and `failed`. A job that never leaves `queued` or `running` for 20 minutes is shown as `failed`. The same request made again while a job is active returns the existing job id.

## 10. Check it works

1. `curl https://api.<DOMAIN>/v1/health` returns `{"status":"ok", ...}`.
2. Download a filing from the UI. The button shows "Processing..." while the job runs, then a toast. Confirm the PDF appears in `s3://<BUCKET>/Downloads/10K/` and its chunks appear in Pinecone.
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
| Chat says "I couldn't search the filings", or downloads fail at the indexing step | `PINECONE_API_KEY` is missing or wrong, or the tasks have no route to the internet (NAT). The backend itself starts and stays healthy either way, so check the logs rather than the health check |
| PDF viewer is blank | S3 bucket CORS missing your frontend origin, or the presigned link expired (1 hour) |
| Answers cut off partway | Worker timeout (15-minute Lambda limit), or the connection was closed before the answer ended |
| Chat says "Sign-in is not set up on the server" (or the WebSocket is refused for everyone) | `AUTH_ISSUER` is missing on the component that checks tokens. In the cloud (`IS_LOCAL=false`) a missing value refuses everyone on purpose |
| The browser console says "blocked by CORS policy" | `CORS_ALLOWED_ORIGINS` on the ECS task doesn't exactly match the page's address (scheme, host and port, no path, no trailing path). In the cloud an unset value allows nobody |
| Login works, but the WebSocket is refused only from the browser | The authorizer Lambda has no `CORS_ALLOWED_ORIGINS` (or the wrong one). It denies any page whose `Origin` isn't listed |
| Downloads or the filing list say "Please sign in" or return 401 | Same causes as the chat: not signed in, expired token, or `AUTH_ISSUER` / `AUTH_CLIENT_ID` missing on the ECS task |
| Chat keeps showing "Sign in" after logging in | The app client's callback URL doesn't match the page's address exactly, or `AUTH_CLIENT_ID` on the backend isn't the client the page uses |
| Login works but the WebSocket is refused | The authorizer isn't attached to `$connect`, the stage wasn't redeployed, or the token is for another pool (check `AUTH_ISSUER`) |
| Download stays "Processing" then fails after 20 minutes | `DOWNLOAD_QUEUE_URL` is set but the worker has no SQS trigger, or the worker can't reach the database. Check `10k-download-worker` logs |
| Download says "The download service is busy" | The API can't send to the queue: wrong `DOWNLOAD_QUEUE_URL` or missing `sqs:SendMessage` on the task role |
| Question sent but nothing comes back | The route Lambda can't send to the queue (check `CHAT_QUEUE_URL` and its role), or the worker has no SQS trigger. Check both functions' CloudWatch logs |
| Worker answers twice | SQS delivered the job again because the visibility timeout is shorter than the answer. Raise it to 15 minutes or more |
| Frontend calls `127.0.0.1` | The frontend was built without `VITE_API_URL` / `VITE_WS_URL` |
| Saved answers vanish after a deploy | `DATABASE_URL` isn't set, so the container is using SQLite |
| Backend can't connect to the database | The security group doesn't allow port 5432 from the backend, or the URL is missing `?sslmode=require` |
