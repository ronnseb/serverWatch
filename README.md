# ServerWatch

A self-hosted server monitoring dashboard with AI-assisted incident analysis.

ServerWatch is a monitoring dashboard I built for my own Debian home server. It brings system resources, Docker containers, network activity and historical monitoring data together in one interface.

It also includes an AI assistant that can analyse monitoring data and investigate historical incidents. It supports locally hosted models through Ollama and cloud models through Azure OpenAI. When Retrieval-Augmented Generation (RAG) is enabled, relevant historical records are retrieved and provided as additional context to the selected model.

## Dashboard

<img width="1812" height="825" alt="ServerWatch dashboard" src="https://github.com/user-attachments/assets/69b5f356-4179-44d1-b9ff-1aee30648297" />

<img width="1798" height="615" alt="ServerWatch monitoring overview" src="https://github.com/user-attachments/assets/36ad7d0d-f48b-4472-9ce9-ff4297a97a83" />

## Features

### System monitoring

- Live CPU, RAM, disk and network statistics.
- Hardware and storage information.
- Server uptime.
- Historical resource usage.

### Docker monitoring

- Overview of running and stopped containers.
- Container resource usage and health information.
- Expandable container details.
- Docker lifecycle events and historical data.

<img width="1736" height="951" alt="Docker monitoring" src="https://github.com/user-attachments/assets/eeda2bc7-cf64-4997-b7cf-3eaeef5a09b6" />

ServerWatch uses Docker for monitoring only. It does not provide controls to start, stop or restart containers.

### AI-assisted incident analysis

The AI assistant helps interpret server telemetry and investigate historical incidents.

- AI chat with streaming responses.
- Analysis of system metrics and historical monitoring data.
- Docker lifecycle event analysis.
- Historical incident retrieval using RAG.
- Local inference through Ollama.
- Cloud inference through Azure OpenAI.
- Model provider selection.
- Saved AI-generated monitoring insights.

For RAG, Nomic Embed Text generates vector embeddings of historical incident records. When a question is submitted, relevant records are retrieved and included as context for the selected language model.

The AI assistant is intended to support incident investigation, not automatically diagnose or establish root causes.

<img width="1551" height="662" alt="image" src="https://github.com/user-attachments/assets/70fd280b-cbc5-430c-86c3-17862b0d58cf" />
(Server Analysis still in development)

## AI provider and RAG evaluation

I tested the AI assistant using two synthetic server incidents from December 1 and December 5, 2026.

Each incident was tested using four configurations:

- Ollama with RAG.
- Ollama without RAG.
- Azure OpenAI with RAG.
- Azure OpenAI without RAG.

I wanted to see how retrieval affects historical incident analysis and how local inference compares with cloud inference.

### Test results

| Configuration | December 1 | December 5 |
|---|---:|---:|
| Ollama + RAG | 195.7 s | 104.9 s |
| Ollama without RAG | 141.9 s | 170.3 s |
| Azure + RAG | 4.3 s | 7.0 s |
| Azure without RAG | 2.4 s | 2.9 s |

These are individual test response times, not benchmark averages.

### Example: December 1 incident

Question:

> What happened to the server on December 1? Look at CPU, RAM and Docker events to identify what went wrong.

| Configuration | Result |
|---|---|
| Ollama + RAG | Retrieved relevant incident information but misinterpreted some memory values and made unsupported causal assumptions. |
| Ollama without RAG | Used unrelated current telemetry and could not identify the historical Docker events. |
| Azure + RAG | Retrieved the relevant monitoring and Docker records and reconstructed the incident timeline. It still made an unsupported causal conclusion. |
| Azure without RAG | Used current telemetry and reported that Docker events were unavailable. |

<table>
  <tr>
    <th></th>
    <th width="45%">Ollama (Qwen 2.5 3B)</th>
    <th width="45%">Azure OpenAI (GPT-4.1 mini)</th>
  </tr>
  <tr>
    <th>RAG on</th>
    <td valign="top"><img width="665" height="383" alt="image" src="https://github.com/user-attachments/assets/470ef1b4-d9e1-4d1e-9baf-c025910b6bbe" />
</td>
    <td valign="top"><img width="687" height="225" alt="image" src="https://github.com/user-attachments/assets/aff0bd93-c2cb-4c4f-a8ec-0328d7ec1bd5" />
</td>
  </tr>
  <tr>
    <th>RAG off</th> 
    <td valign="top"><img width="675" height="231" alt="image" src="https://github.com/user-attachments/assets/a508483c-feb8-4d4e-b296-1aeaa6ed89b0" />
</td>
    <td valign="top"><img width="692" height="240" alt="image" src="https://github.com/user-attachments/assets/f44d21da-c6ea-483d-a60b-bc6ab3408ba2" />
</td>
  </tr>
</table>

### Example: December 5 incident

Question:

> What happened to the server on December 5? Check disk usage, network activity and Docker events. What should I investigate to prevent this happening again?

| Configuration | Result |
|---|---|
| Ollama + RAG | Identified the disk and network abnormalities but initially missed part of the disk timeline and made unsupported assumptions about the container restart. |
| Ollama without RAG | Failed to retrieve the historical incident and focused on Docker daemon availability. |
| Azure + RAG | Correctly identified the disk increase, network degradation and Docker lifecycle sequence. It distinguished correlation from proven causation. |
| Azure without RAG | Used current telemetry instead of the historical incident and missed the synthetic events. |

<table>
  <tr>
    <th></th>
    <th width="45%">Ollama (Qwen 2.5 3B)</th>
    <th width="45%">Azure OpenAI (GPT-4.1 mini)</th>
  </tr>
  <tr>
    <th>RAG on</th>
    <td valign="top"><img width="683" height="373" alt="edited" src="https://github.com/user-attachments/assets/a31edf12-1574-41b6-947e-8bba5aa222c4" />
</td>
    <td valign="top"><img width="681" height="320" alt="image" src="https://github.com/user-attachments/assets/ff5f24cf-4640-44ff-90c1-1b4db0121d0c" />
</td>
  </tr>
  <tr>
    <th>RAG off</th>
    <td valign="top"><img width="680" height="356" alt="image" src="https://github.com/user-attachments/assets/af99b54f-a74f-460e-8474-83ee049e2249" />
</td>
    <td valign="top"><img width="677" height="272" alt="image" src="https://github.com/user-attachments/assets/29a4a55a-84b9-44c6-bdf8-95be5db4ecf7" />
</td>
  </tr>
</table>

### Evaluation findings

- With RAG, the models could access synthetic incident records that they missed without it.
- Azure OpenAI with RAG gave the most accurate incident summaries in these tests.
- Ollama with RAG retrieved relevant information, but it was slower and interpreted it less consistently.
- Without RAG, the models often used current server telemetry instead of the requested historical incident.

Retrieving the right records didn't guarantee a correct answer. Models sometimes omitted measurements, confused timestamps or claimed causes the data didn't support.

These tests use only two synthetic incidents, with one question each, so treat them as examples and not a formal benchmark.

## Architecture

ServerWatch uses a React frontend and a Python FastAPI backend.

The backend collects system and Docker information, stores monitoring history in SQLite and provides data to the frontend and AI service.

The AI service supports two inference providers:

- Ollama for locally hosted language models.
- Azure OpenAI for cloud-hosted language models.

When RAG is enabled, historical incident records are embedded using Nomic Embed Text. Relevant records are retrieved using vector similarity and passed to the selected language model as additional context.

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
    Nomic --> RAG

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

Interactive API documentation:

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

AI features depend on the selected provider being configured and accessible.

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

I develop on my laptop, push changes to GitHub and deploy them to my home server.

## Future improvements

- More detailed hardware monitoring.
- Improved service monitoring and alerting.
- More complete Docker event history.
- Faster local AI responses.
- Improved historical incident retrieval.
- More accurate evidence-based AI analysis.

## Why I built it

I built ServerWatch to solve a problem in my own home server environment and to gain practical experience with Linux administration, Docker, networking and full-stack development.

It has also let me try AI integration, local model hosting, cloud inference and RAG in a real application. I'm still developing it, and I use it both to monitor my server and to learn.
