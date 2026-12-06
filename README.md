# ServerWatch

**My self-hosted dashboard for monitoring my home server.**

ServerWatch is a project I built to monitor my own Linux server and the services running on it. It gives me an overview of CPU, RAM, storage, network activity and Docker containers through one dashboard.

My server runs several services, including **Family Files** for file storage and a **Minecraft server** that my friends can connect to through Playit. I also use Tailscale and a host firewall to keep remote access private and controlled.

I built ServerWatch to make managing my server easier while learning more about Linux, Docker, networking and full-stack development.

---

## Dashboard preview

<img width="1812" height="825" alt="image" src="https://github.com/user-attachments/assets/69b5f356-4179-44d1-b9ff-1aee30648297" />
<img width="1798" height="615" alt="image" src="https://github.com/user-attachments/assets/36ad7d0d-f48b-4472-9ce9-ff4297a97a83" />


## Features

### System monitoring
- Live CPU, RAM, disk and network statistics.
- Hardware and storage information.
- Server uptime and historical resource usage.

### Docker monitoring
- Running and stopped container overview.
- Container resource usage and health information.
- Expandable container details.
- Docker lifecycle events and historical data.
  
<img width="1736" height="951" alt="image" src="https://github.com/user-attachments/assets/eeda2bc7-cf64-4997-b7cf-3eaeef5a09b6" />


ServerWatch is read-only and does not provide Docker start, stop or restart controls.

### AI analysis
- Local AI integration through Ollama.
- AI chat and streamed responses.
- Analysis of system metrics, history and Docker information.
- Saved monitoring insights.

<img width="1746" height="715" alt="image" src="https://github.com/user-attachments/assets/2b3e8d91-2221-4e40-bd93-5c7a2173c89e" />

## My server

My server runs Debian Linux and hosts several services:

| Service | Purpose |
| --- | --- |
| Family Files | Family file storage |
| Minecraft server | Minecraft multiplayer through Playit |
| ServerWatch | Server monitoring dashboard |
| Ollama | Local AI analysis |
| Tailscale | Private network access |
| Host firewall | Controls network access |

ServerWatch helps me keep track of these services and understand how my server is performing.

## Technology stack

| Area | Technology |
| --- | --- |
| Frontend | React, JavaScript, Vite |
| Backend | Python, FastAPI, Uvicorn |
| Monitoring | psutil, Linux hardware interfaces |
| Containers | Docker SDK |
| Database | SQLite |
| AI | Ollama, httpx |
| Networking | Tailscale, host firewall |
| Operating system | Debian Linux |

## Architecture

The React frontend communicates with a FastAPI backend running on my server. The backend collects system and Docker information, stores historical data in SQLite and optionally communicates with Ollama.

```mermaid
flowchart TD
    Laptop["My laptop / Browser"]
    Frontend["React + Vite"]
    VPN["Tailscale"]
    API["FastAPI backend"]
    Linux["Linux hardware and metrics"]
    Docker["Docker containers"]
    DB[("SQLite database")]
    AI["Ollama AI"]

    Laptop --> Frontend
    Frontend --> VPN
    VPN --> API
    API --> Linux
    API --> Docker
    API --> DB
    API --> AI
```

## Getting started

### Requirements
- Linux
- Python 3.11+
- Node.js and npm
- Docker (optional)
- Ollama (optional)

### Backend

```sh
cd backend
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Start the development backend:

```sh
export SERVERWATCH_ENV=development
export SERVERWATCH_BIND_HOST=127.0.0.1
python run_server.py
```

The API runs on port `8000`. Documentation is available at `/docs`.

### Frontend

```sh
cd frontend
cp .env.example .env
npm install
npm run dev
```

Open the Vite URL shown in the terminal, normally `http://localhost:5173`.

## Environment variables

### Backend

| Variable | Purpose |
| --- | --- |
| `SERVERWATCH_ENV` | Development or production mode |
| `SERVERWATCH_BIND_HOST` | Backend listening address |
| `SERVERWATCH_PORT` | Backend port |
| `SERVERWATCH_CORS_ORIGINS` | Allowed frontend origins |
| `OLLAMA_BASE_URL` | Ollama API address |
| `OLLAMA_MODEL` | Ollama model name |

### Frontend

| Variable | Purpose |
| --- | --- |
| `VITE_API_BASE_URL` | Backend API address |

The SQLite database path is fixed at `/mnt/mirror/serverwatch/data/serverwatch.db`.

## API

The FastAPI backend provides these main endpoints:

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/metrics` | System metrics |
| GET | `/hardware` | Hardware information |
| GET | `/network` | Network statistics |
| GET | `/metrics/history` | Historical metrics |
| GET | `/containers` | Docker containers |
| GET | `/containers/{container_id}/details` | Container details |
| GET | `/ai/status` | Ollama status |
| POST | `/ai/chat` | AI chat |
| POST | `/ai/chat/stream` | Streaming AI chat |
| POST | `/ai/analyze` | AI analysis |
| GET | `/ai/insights` | Saved insights |

Full API documentation is available through FastAPI at `/docs`.

## Database

ServerWatch uses SQLite to store monitoring history and AI insights.

Database location:

`/mnt/mirror/serverwatch/data/serverwatch.db`

Important tables include:
- `system_metrics`
- `container_metrics`
- `docker_events`
- `docker_event_collector_state`
- `insights`

## Security and deployment

I use Tailscale for private access to my server and a host firewall to control incoming network connections.

ServerWatch is intended to be accessible through the private network rather than the public internet. It does not have its own login system, so network access restrictions are important.

The backend accesses Docker locally and does not expose the Docker socket over the network.

My development workflow is to write code on my laptop using VS Code, push changes to GitHub and deploy them to my server.

## Future improvements

Some things I would like to improve:
- More detailed hardware monitoring.
- Better service monitoring and alerts.
- More complete Docker event history.
- Improved AI response speed.

## Why I built it

I built ServerWatch because I wanted a better way to monitor the server that runs my family's files, my Minecraft server and my other self-hosted services.

It is a practical tool for my own setup, but also a way to develop my skills in Linux administration, Docker, networking, Python and React.
