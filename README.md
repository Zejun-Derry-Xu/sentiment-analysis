# 🧱 The Hoya Wall

### 👉 [**Try it live: sentiment-analysis.cis240466.projects.jetstream-cloud.org**](https://sentiment-analysis.cis240466.projects.jetstream-cloud.org/)

A campus forum that reads the room. Write a post and, a few seconds later, two AI models tell you how it *feels*: an **emoji sticker** for the emotion (28 kinds) and a **positive / neutral / negative** tag. If 300 people post at once, the server **calls in extra workers by itself** and sends them home when it's quiet again.

*Final project · DML (Georgetown DSAN) · Fall 2026 · Zejun (Derry) Xu, Sheryll Liu, Peipei Ji*

## 🔑 Demo accounts: just log in and play

| Username | Password | What you can do |
|---|---|---|
| **`student1`** | **`123456`** | Post, see emotion stickers and sentiment tags |
| **`student2`** | **`123456`** | Same as student1, so you can watch two users at once |
| **`admin`** | **`123456`** | Everything above, plus Admin Dashboard and Performance Monitor (stress test) |

> The forum is shared by everyone using these accounts, so please post fictional content only.

<sub>☁️ If the site doesn't load, the cloud server is probably paused. Contact the maintainer to switch it on, and you can start playing.</sub>

## 🎮 Try it in a minute

1. Open the link above and log in with one of the accounts (or register your own), then pick a topic.
2. Post something happy, then something grumpy. Watch the stickers.
3. Admins: open **Performance Monitor** and hit **Run stress test (300 posts)** to watch the autoscaler at work.

## 🗺️ How it works

![How it works](docs/architecture/overview.png)

- **Posting never waits for the AI.** The post is saved with two to-do jobs, one per model, and the page answers right away.
- **Workers do the AI part in the background** and write results back; the page picks them up a few seconds later.
- **Busy? More workers.** When jobs pile up, extra model copies wake up (up to 4 of each). After 30 quiet seconds they go back to sleep.
- **Everything is measured:** model accuracy on public test sets, time for every post, and stress tests.

## ⚙️ Technical architecture

![Technical architecture](docs/architecture/technical.png)

| Design choice | Why |
|---|---|
| **PostgreSQL is also the job queue** (`FOR UPDATE SKIP LOCKED`, job leases) | Many workers share one queue without taking the same job. No Redis. A crashed worker's job goes back in line. |
| **One queue per model** | If one model fails, the post and the other result are safe. |
| **Autoscaler on plain Docker Compose** | Reads queue length every 2 s; starts, pauses and resumes model containers through the Docker API. Paused copies keep the model loaded, so they wake in about a second. |
| **Models as black boxes**, pinned versions, CPU only | Easy to swap. Every result records which model version produced it. |
| **Only Caddy is public** (HTTPS, ports 80/443) | Database and models stay on the private Docker network. |

**Stack:** React + TypeScript · FastAPI · PostgreSQL · Docker Compose · Caddy · ONNX Runtime · PyTorch · Ollama, on one Jetstream2 VM (16 vCPU, 60 GB RAM).

## 📊 Results

**300 posts at once, on Jetstream2:**

| | Autoscaling OFF | Autoscaling ON |
|---|---|---|
| All results back | 23.7 s | **9.5 s** (2.5× faster) |
| Slowest 5% waited | 20.9 s | **7.4 s** |
| Waited over 6 s | 75% of posts | **33%** |

![Without vs with autoscaling](docs/autoscale-compare-jetstream.png)

**Deployed models vs a classic baseline.** Same full official test sets; the baseline (TF-IDF + logistic regression) is trained on the full official training sets, about 43k and 46k examples.

| Task | Metric | TF-IDF + LR | **Deployed model** |
|---|---|---|---|
| Emotion, 28 labels · GoEmotions, 5,427 Reddit posts | Micro-F1 | 45.5% | **58.9%** |
| | Macro-F1 | 28.4% | **45.2%** |
| Sentiment, 3 classes · TweetEval, 12,284 tweets | Accuracy | 59.2% | **72.2%** |
| | Macro-F1 | 57.4% | **72.4%** |

Why the gap: TF-IDF only counts which words appear. The deployed RoBERTa models read the whole sentence in context (word order, phrases like "not bad"), and the biggest gain is on rare emotions (Macro-F1 +17 points). Models: RoBERTa GoEmotions (ONNX) and Cardiff Twitter RoBERTa, used as published by their authors; we did not fine-tune them. Reproduce with [`experiments/baselines/run.py`](experiments/baselines/run.py).

**Topic summaries** (Qwen3.5 4B): asking for 1–3 short bullets instead of an open summary cut generation from about 15 s to about 4 s; repeat visits are served from cache in about 0.1 s.

## 🙋 Team

| | |
|---|---|
| **Zejun (Derry) Xu** | Core system and backend: architecture, FastAPI, database and job queue, workers, model integration, evaluation, dashboards, stress tests and autoscaling, deployment, tests |
| **Sheryll Liu** | Feature design and the look of the site: The Hoya Wall redesign, posters and navigation, date filters, anonymous posting, event invitations |
| **Peipei Ji** | Product and feature design: target users, scope, user brief, testing guide and feedback process |

## ⚠️ Good to know

- English only. The models learned from Reddit and Twitter, so campus slang and sarcasm can fool them.
- They describe the **text**, not the person. Nothing is auto-removed; human fixes never overwrite the model output.
- Autoscaling adds copies on one server, not more servers.

## 💻 Run it yourself

Needs Docker.

```sh
sh scripts/setup.sh          # then open http://localhost:5180
```

Everything else (APIs, model details, evaluation, deployment, autoscaling settings) is in the **[full reference](docs/REFERENCE.md)**. Also: [user brief](USER_BRIEF.md) · [cloud measurements](docs/jetstream-dual-validation.md) · [changelog](CHANGELOG.md).
