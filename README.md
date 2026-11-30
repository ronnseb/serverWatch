\# ServerWatch\
\
\*\*A self-hosted dashboard for monitoring Linux system resources and Docker containers, with optional local AI-assisted analysis.\*\*\
\
ServerWatch combines a React dashboard with a FastAPI backend. It reads host and Docker metrics, stores history locally, and optionally uses Ollama to analyze observed data.\
\
\## Contents\
\
\- [Overview]\(#overview)\
\- [Screenshots]\(#screenshots)\
\- [Features]\(#features)\
\- [Technology stack]\(#technology-stack)\
\- [Architecture]\(#architecture)\
\- [Getting started]\(#getting-started)\
\- [Environment variables]\(#environment-variables)\
\- [API]\(#api)\
\- [Database]\(#database)\
\- [Testing]\(#testing)\
\- [Security and deployment notes]\(#security-and-deployment-notes)\
\- [Limitations and future improvements]\(#limitations-and-future-improvements)\
\
\## Overview\
\
ServerWatch gives administrators a local dashboard for Linux host resources and Docker state without relying on a hosted monitoring service. The browser requests information from the FastAPI backend; only the backend reads Docker and SQLite.\
\
\
\## Features\
\
\### System monitoring\
\
\- Live CPU, memory, disk, network, and uptime measurements.\
\- Hardware and disk details when reported by the host operating system.\
\- Recent resource trends and locally stored metric history.\
\
\### Docker monitoring\
\
\- Running and stopped containers with health and resource information.\
\- Expandable, read-only container details and collected lifecycle events.\
\- Historical container resource samples.\
\
ServerWatch does not provide Docker start, stop, restart, or delete controls.\
\
\### AI analysis\
\
\- Optional Ollama status, chat, and streamed responses.\
\- Saved analysis insights grounded in available ServerWatch metrics, history, and Docker data.\
\
The dashboard is responsive and reports unavailable measurements or services rather than inventing values.\
\
\## Technology stack\
\
\| Area | Technology |\
\| --- | --- |\
\| Frontend | React, JavaScript, Vite |\
\| Backend API | Python, FastAPI, Uvicorn |\
\| Host metrics | \`psutil\` and Linux hardware interfaces where available |\
\| Docker monitoring | Official Python Docker SDK |\
\| Persistence | SQLite |\
\| AI integration | Ollama HTTP API through \`httpx\` |\
\| Tests | Python \`unittest\`, Node.js built-in test runner |\
\
\## Architecture\
\
\`\`\`mermaid\
flowchart LR\
&#x20;   Browser["Browser on laptop"]\
&#x20;   Frontend["React + Vite frontend"]\
&#x20;   API["FastAPI backend"]\
&#x20;   Host["Linux host metrics\<br/>psutil and hardware interfaces"]\
&#x20;   Docker["Docker daemon\<br/>local Docker API"]\
&#x20;   Ollama["Ollama service\<br/>HTTP API"]\
&#x20;   DB[("SQLite database\<br/>/mnt/mirror/serverwatch/data/serverwatch.db")]\
\
&#x20;   Browser --> Frontend\
&#x20;   Frontend -->|"HTTP / JSON and NDJSON"| API\
&#x20;   API --> Host\
&#x20;   API -->|"read-only monitoring calls"| Docker\
&#x20;   API -->|"optional AI requests"| Ollama\
&#x20;   API -->|"history, events, insights"| DB\
\`\`\`\
\
In the production setup, the browser frontend may run on a laptop and connect to the backend over the private Tailscale network. The backend runs on the monitored Linux host. Docker is accessed locally by the backend. Ollama requests go to \`OLLAMA_BASE_URL\`, which defaults to loopback; if configured to use a remote Ollama endpoint, monitoring context is sent to that endpoint over HTTPS.\
\
\## Getting started\
\
\### Requirements\
\
\- Linux host for the intended monitoring setup.\
\- Python 3.11 or newer.\
\- Node.js and npm versions supported by the installed Vite release.\
\- Docker on the monitored host for container monitoring (optional).\
\- Ollama and a locally available model for AI features (optional).\
\- Write access to the configured SQLite database directory.\
\
The database path is fixed at \`/mnt/mirror/serverwatch/data/serverwatch.db\`; there is no environment variable to change it. Before starting the backend, ensure its operating-system user can create the parent directory and read and write the database file. The backend attempts to create a missing parent directory, but cannot bypass filesystem permissions. Preserve this path when using an existing database.\
\
\### Backend\
\
From the repository root:\
\
\`\`\`sh\
cd backend\
python3 -m venv .venv\
. .venv/bin/activate\
python -m pip install -r requirements.txt\
cp .env.example .env\
\`\`\`\
\
For local development, set \`SERVERWATCH_ENV=development\` and \`SERVERWATCH_BIND_HOST=127.0.0.1\`. Then start the backend from the \`backend\` directory:\
\
\`\`\`sh\
SERVERWATCH_ENV=development \\\
SERVERWATCH_BIND_HOST=127.0.0.1 \\\
python run_server.py\
\`\`\`\
\
The API listens on port \`8000\` by default. The FastAPI interactive documentation is available at \`http\://127.0.0.1:8000/docs\`.\
\
\### Frontend\
\
In a second terminal:\
\
\`\`\`sh\
cd frontend\
cp .env.example .env\
npm install\
npm run dev\
\`\`\`\
\
Open the local Vite URL printed in the terminal, normally \`http\://localhost:5173\`. The example frontend configuration points to \`http\://127.0.0.1:8000\`.\
\
For a frontend running on another device, set \`VITE_API_BASE_URL\` to the backend address reachable from that device, and configure the backend CORS origin to match the browser's frontend origin exactly. CORS is not authentication.\
\
\### Production network setup\
\
Set \`SERVERWATCH_ENV=production\` and set \`SERVERWATCH_BIND_HOST\` to the Tailscale IPv4 or IPv6 address assigned to the backend host. Start the service through \`python run_server.py\`; launching \`uvicorn main:app\` directly bypasses the launcher's bind validation.\
\
The backend has no application-level login, API token, or Tailscale identity verification. Network reachability is the access boundary. Configure Tailscale ACLs and the host firewall separately to restrict access to intended tailnet clients and deny access from public interfaces. Binding configuration does not configure or verify those host-level controls. Do not expose the Docker socket over the network.\
\
\## Environment variables\
\
Copy the example files and provide environment-specific values. They contain placeholders and defaults only; do not put credentials or secrets in frontend variables.\
\
\### Backend\
\
\| Variable | Purpose | Default / example |\
\| --- | --- | --- |\
\| \`SERVERWATCH_ENV\` | Selects \`development\` or \`production\` launcher policy. | \`production\` |\
\| \`SERVERWATCH_BIND_HOST\` | IP address for the backend listener. Development defaults to loopback; production requires a Tailscale address. | \`127.0.0.1\` for development |\
\| \`SERVERWATCH_PORT\` | Backend listening port. | \`8000\` |\
\| \`SERVERWATCH_CORS_ORIGINS\` | Comma-separated exact browser origins allowed by CORS. | \`http\://localhost:5173\` in the example file |\
\| \`OLLAMA_BASE_URL\` | Ollama HTTP(S) API base URL. Non-loopback endpoints must use HTTPS. | \`http\://127.0.0.1:11434\` |\
\| \`OLLAMA_MODEL\` | Model name available in Ollama. | \`qwen2.5:3b\` |\
\
\`SERVERWATCH_DB_PATH\` is not a supported setting. The database path remains \`/mnt/mirror/serverwatch/data/serverwatch.db\`.\
\
\### Frontend\
\
\| Variable | Purpose | Default |\
\| --- | --- | --- |\
\| \`VITE_API_BASE_URL\` | Base URL used by the browser to call the backend. | \`http\://127.0.0.1:8000\` |\
\
Vite embeds frontend environment variables in the built client. Treat them as public configuration, not as a place for secrets.\
\
\## API\
\
All routes are served by FastAPI. Unless noted otherwise, request and response bodies use JSON.\
\
\| Method | Path | Description |\
\| --- | --- | --- |\
\| \`GET\` | \`/\` | Basic API welcome response. |\
\| \`GET\` | \`/health\` | API process health response; does not guarantee Docker or Ollama availability. |\
\| \`GET\` | \`/metrics\` | Current hostname, CPU, RAM, root filesystem usage, and uptime. |\
\| \`GET\` | \`/hardware\` | Detected hardware and disk information; unavailable fields may be null or omitted. |\
\| \`GET\` | \`/network\` | Network interfaces, addresses, status, and traffic rates. |\
\| \`GET\` | \`/metrics/history\` | Stored system metric samples. |\
\| \`GET\` | \`/containers\` | Docker container snapshots, including stopped containers. Read-only; Docker errors return a service-unavailable response. |\
\| \`GET\` | \`/containers/{container_id}/details\` | Detailed read-only inspect data and recently collected Docker events for a container. |\
\| \`GET\` | \`/ai/status\` | Ollama connectivity and configured model availability. |\
\| \`POST\` | \`/ai/chat\` | Non-streaming AI response using the supplied message and available monitoring context. |\
\| \`POST\` | \`/ai/chat/stream\` | Streaming chat as newline-delimited JSON (\`token\`, \`done\`, or \`error\` records). |\
\| \`POST\` | \`/ai/analyze\` | Generate and save an analysis insight from the selected monitoring period. |\
\| \`GET\` | \`/ai/insights\` | Retrieve saved AI insights. |\
\
Request schemas, query parameters, and response models are documented in FastAPI's interactive API documentation at \`/docs\` when the backend can be reached.\
\
\## Database\
\
SQLite is stored at the unchanged path \`/mnt/mirror/serverwatch/data/serverwatch.db\`. The backend initializes tables on startup and creates the parent directory when possible.\
\
The main tables are \`system_metrics\` (host samples), \`container_metrics\` (Docker resource samples), \`docker_events\` and \`docker_event_collector_state\` (event history and collector progress), and \`insights\` (saved AI analyses). System and container metric samples older than 90 days are removed during collection.\
\
Other tables (\`events\`, \`service_checks\`, and \`host_info\`) remain in the schema for existing or future use and may not be populated by current collectors. The schema declares no foreign-key relationships; Docker history is associated by container ID and timestamp.\
\
\## Testing\
\
Backend tests use Python's built-in \`unittest\` runner. From the repository root, with the backend virtual environment installed:\
\
\`\`\`sh\
backend/.venv/bin/python -m unittest discover -s backend -v\
\`\`\`\
\
Frontend request and streaming tests use Node's built-in test runner:\
\
\`\`\`sh\
cd frontend\
node --test src/aiRequest.test.js\
\`\`\`\
\
Run frontend linting and create a production build with:\
\
\`\`\`sh\
cd frontend\
npm run lint\
npm run build\
\`\`\`\
\
There is currently no \`npm test\` script. The production build output is written to \`frontend/dist\`.\
\
\## Security and deployment notes\
\
\- There is no application-level authentication or authorization. Any client that can reach the API listener can call its routes.\
\- Production binding is restricted by \`run_server.py\` to a Tailscale interface IP. This is not a substitute for firewall rules or Tailscale ACLs.\
\- CORS only controls browser cross-origin behavior; it does not prevent non-browser clients from reaching the API.\
\- Proxy headers are disabled by the launcher. Avoid placing the API behind a proxy unless its trust and network boundaries are deliberately configured.\
\- The backend uses the Docker SDK locally. Do not expose the Docker socket over the network; access to a Docker socket can grant extensive host control.\
\- Ollama is optional. Its status and AI endpoints can fail when the service or configured model is unavailable.\
\- AI prompts include monitoring context and are sent to the configured Ollama endpoint. The default endpoint is local; configure only an endpoint you trust.\
\- Sensor readings and some hardware properties depend on kernel and hardware support. ServerWatch reports missing measurements as unavailable instead of estimating them.\
\
\## Limitations and future improvements\
\
Current limitations include the absence of user authentication, dependence on external firewall and tailnet policy for access restriction, and hardware readings that vary by platform. Docker lifecycle history is limited to the period for which the collector has been running and successfully recording events.\
\
Potential future work, not yet implemented, includes:\
\
\- Add sanitized desktop and mobile screenshots to this README.\
\- Add authenticated access if the deployment ever needs to extend beyond a tightly controlled private network.\
\- Expand alerting and service-check collection.\
\- Introduce versioned database migrations as the schema evolves.\