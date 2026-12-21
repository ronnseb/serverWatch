# ServerWatch

A self-hosted server monitoring dashboard with AI-powered incident analysis.

I built ServerWatch for my own Debian home server. It's a single dashboard for system resources, Docker containers, network activity and past incidents.

AI analysis can run on local models through Ollama or cloud models through Azure OpenAI. A retrieval-augmented generation (RAG) system gives the model extra operational context from historical incident data.

The project covers Linux system monitoring, container management, networking, full-stack development and AI integration.

## Dashboard

<img width="1812" height="825" alt="ServerWatch dashboard" src="https://github.com/user-attachments/assets/69b5f356-4179-44d1-b9ff-1aee30648297" />

<img width="1798" height="615" alt="ServerWatch monitoring overview" src="https://github.com/user-attachments/assets/36ad7d0d-f48b-4472-9ce9-ff4297a97a83" />

## Features

### System monitoring
- Live CPU, RAM, disk and network statistics.
- Hardware and storage information.
- Server uptime and historical resource usage.

### Docker monitoring
- Overview of running and stopped containers.
- Container resource usage and health information.
- Expandable container details.
- Docker lifecycle events and historical data.

<img width="1736" height="951" alt="Docker monitoring" src="https://github.com/user-attachments/assets/eeda2bc7-cf64-4997-b7cf-3eaeef5a09b6" />

ServerWatch is read-only and does not provide Docker start, stop or restart controls.

### AI-powered incident analysis

The AI helps interpret monitoring data and investigate past incidents.

- AI chat with streaming responses.
- Analysis of system metrics, monitoring history and Docker events.
- Historical incident retrieval using RAG.
- Local inference through Ollama.
- Cloud inference through Azure OpenAI.
- Model provider selection.
- Saved AI-generated monitoring insights.

For RAG, Nomic Embed Text generates embeddings of historical incidents, which are used to retrieve relevant context for AI questions.

<img width="1746" height="715" alt="ServerWatch AI interface" src="https://github.com/user-attachments/assets/2b3e8d91-2221-4e40-bd93-5c7a2173c89e" />

## Architecture

ServerWatch has a React frontend and a Python FastAPI backend.

The backend collects system and Docker information, stores monitoring history in SQLite and provides context to the AI service.

The AI layer supports two inference providers:
- Ollama for locally hosted models, including Qwen 2.5 3B.
- Azure OpenAI for cloud-hosted models, including GPT-4.1 mini.

When RAG is enabled, the backend uses historical incident embeddings to retrieve relevant records before generating an answer.

```mermaid
flowchart TD
    Browser["Browser"]
    Frontend["React + Vite"]
    API["FastAPI backend"]

    Linux["Linux system metrics"]
    Docker["Docker API"]
    DB[("SQLite database")]

    RAG["Incident retrieval"]
    Nomic["Nomic Embed Text"]
    Ollama["Ollama / Qwen 2.5 3B"]
    Azure["Azure OpenAI / GPT-4.1 mini"]

    Browser --> Frontend
    Frontend --> API

    API --> Linux
    API --> Docker
    API --> DB

    API --> RAG
    DB --> RAG
    RAG --> Nomic
    RAG --> Ollama
    RAG --> Azure
```

## Technology stack

| Area | Technology |
|---|---|
| Frontend | React, JavaScript, Vite |
| Backend | Python, FastAPI, Uvicorn |
| Monitoring | psutil, Linux system interfaces |
| Containers | Docker SDK |
| Database | SQLite |
| AI inference | Ollama, Azure OpenAI |
| Language models | Qwen 2.5 3B, GPT-4.1 mini |
| Embeddings | Nomic Embed Text |
| Retrieval | Vector embeddings, cosine similarity |
| Networking | Tailscale, host firewall |
| Operating system | Debian Linux |

## My server

ServerWatch runs on my Debian home server, which hosts several services:

| Service | Purpose |
|---|---|
| Family Files | Family file storage |
| Minecraft server | Multiplayer server accessed through Playit |
| ServerWatch | Monitoring dashboard |
| Ollama | Local AI inference |
| Tailscale | Private network access |
| Host firewall | Network access control |

I access the dashboard through my private Tailscale network. It isn't exposed directly to the public internet.

## Getting started

### Requirements

- Linux
- Python 3.11+
- Node.js and npm
- Docker (optional, for Docker monitoring)
- Ollama (optional, for local AI inference)
- Azure deployment and credentials (optional, for Azure AI)

### Backend

```sh
cd backend
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Configure the required environment variables in `.env`.

Start the development backend:

```sh
export SERVERWATCH_ENV=development
export SERVERWATCH_BIND_HOST=127.0.0.1
python run_server.py
```

The API runs on port `8000`.

Interactive API documentation is available at:

`http://localhost:8000/docs`

### Frontend

```sh
cd frontend
cp .env.example .env
npm install
npm run dev
```

Open the Vite URL shown in the terminal, normally:

`http://localhost:5173`

### AI configuration

For local inference, configure an accessible Ollama instance and select the model you want.

For Azure AI, configure Azure credentials and an available model deployment. The backend uses Azure identity authentication, so credentials aren't exposed in the frontend.

## API

These are the main FastAPI endpoints:

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/metrics` | Current system metrics |
| GET | `/hardware` | Hardware information |
| GET | `/network` | Network statistics |
| GET | `/metrics/history` | Historical metrics |
| GET | `/containers` | Docker containers |
| GET | `/containers/{container_id}/details` | Container details |
| GET | `/ai/status` | AI provider status |
| POST | `/ai/chat` | AI chat |
| POST | `/ai/chat/stream` | Streaming AI chat |
| POST | `/ai/analyze` | AI analysis |
| GET | `/ai/insights` | Saved insights |

Full API documentation is available through FastAPI at `/docs`.

## Database

ServerWatch uses SQLite to store monitoring history, Docker events, incident information and AI insights.

The production database is stored at:

`/mnt/mirror/serverwatch/data/serverwatch.db`

Important tables include:

- `system_metrics`
- `container_metrics`
- `docker_events`
- `docker_event_collector_state`
- `incident_embeddings`
- `insights`

## Security and deployment

ServerWatch is designed for private network access.

- Tailscale provides private remote access.
- A host firewall controls incoming connections.
- The backend accesses Docker locally.
- The Docker socket is not exposed over the network.
- The application does not currently implement its own user authentication, so network access restrictions are important.

I develop on my laptop in VS Code, push changes to GitHub and deploy them to my home server.

## Future improvements

- More detailed hardware monitoring.
- Improved service monitoring and alerting.
- More complete Docker event history.
- Faster AI responses.
- Better incident analysis and retrieval.

## Why I built it

I built ServerWatch to solve a problem in my own home server environment and to get practical experience with Linux administration, Docker, networking and full-stack development.

It has also let me try AI integration, local model hosting, cloud inference and RAG in a real application.

The project is actively developed. I use it as a monitoring tool and as a way to learn.
