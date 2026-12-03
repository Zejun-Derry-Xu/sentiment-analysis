# Campus Forum changelog

## 2026-12-03 — Continuous integration

- Add a GitHub Actions workflow (`.github/workflows/ci.yml`) that runs on every pull request and push to main. It has four jobs:
  - the backend pytest suite in Docker against a separate test database;
  - the frontend type check and build;
  - validation of the production and local compose files, plus a build of the web and sentiment images;
  - a guard that fails if a `.env` file, private key or database dump is committed.

## 2026-11-29 — Autoscaling classifier workers (optional)

- Add `compose.autoscale.yaml` and an `autoscaler` service. They add or remove emotion workers and sentiment model/worker pairs as the queue grows and shrinks. Spare replicas wait paused, already loaded. The base Compose setup is unchanged.
- Worker replicas share the Postgres queue. The lock-holding emotion worker stays primary for evaluations and benchmarks. Sentiment workers rotate across the active model replicas and skip any that cannot be reached, without using up a job's retries.
- Performance Monitor: an Autoscaling panel shows replicas and backlog over time, and a 300-post surge test. **Compare runs** shows a saved run without autoscaling next to one with it. Saved results survive Clear Run. Load-run cooldown drops from two minutes to 20 seconds.
- Add `scripts/autoscale-demo.py` to run the surge from a terminal. Migration 8 only adds tables and columns.

## 2026-11-29 — Editable emotion labels

- Admins can fix the emotion labels on any post, and authors on their own posts, when the model gets them wrong. The edit replaces the model's labels in the post card, filters, and dashboard counts. The original model output is kept and shown for reference, and every edit stays in the post history. Official evaluations are unaffected.

## 2026-11-28 — Hoya Wall navigation and filters

- Restyle the signed-in header with a compact Georgetown-blue masthead, serif italic wordmark, adjacent flyer/account controls, and a cream navigation row. Keep Evaluation on the right and show only the account initial.
- Refine the welcome page headline and spacing, remove decorative posters and demo notices, add password visibility controls, and display validation errors as plain red text. Keep both inputs cream, including browser autofill.
- Add a Campus category and independent discussion board through migration 7 without changing existing posts or analyses.
- Combine category, discussion-board, search, and date filters on the poster wall. Dates describe linked discussion boards, not verified event times. Explore the wall and Reset filters restore all posters.
- Verify the frontend production build and the PostgreSQL test suite.

## 2026-11-14 — Accounts, monitoring, and automatic topic summaries

Application revision deployed to Jetstream2: [`295357f`](https://github.com/Zejun-Derry-Xu/sentiment-analysis/commit/295357f7c3415e6b9724d2b9f3d26941ccad9496).

### Fixes from peer testing

- Reject posts made entirely of whitespace or invisible format characters before they reach the analysis queues. The sentiment card now warns when it reaches the 512-token limit. [#3](https://github.com/Zejun-Derry-Xu/sentiment-analysis/issues/3)
- Give each topic a shareable URL and restore it after a refresh or sign-in. Save drafts by account and topic, and ask before replacing a draft with an example prompt. [#2](https://github.com/Zejun-Derry-Xu/sentiment-analysis/issues/2) · [#4](https://github.com/Zejun-Derry-Xu/sentiment-analysis/issues/4)
- Add overall and per-topic dashboard statistics with date filters. Topic cards compare negative, neutral, and positive counts in an emoji bar chart. The evaluation page explains that GoEmotions and TweetEval scores come from labeled test sets. [#1](https://github.com/Zejun-Derry-Xu/sentiment-analysis/issues/1) · [#3](https://github.com/Zejun-Derry-Xu/sentiment-analysis/issues/3) · [#5](https://github.com/Zejun-Derry-Xu/sentiment-analysis/issues/5)

### Accounts and permissions

- Add registration and password sign-in for unique usernames. Account owners can recover their post history from another browser. Passwords are stored as salted scrypt hashes.
- Enforce administrator permissions on the server for topic creation, moderation, and performance controls. Preserve existing anonymous posts and analyses while ending the old anonymous sessions. [#2](https://github.com/Zejun-Derry-Xu/sentiment-analysis/issues/2) · [#5](https://github.com/Zejun-Derry-Xu/sentiment-analysis/issues/5)

### Logs, traces, and performance

- **Post Classifiers** runs 100 synthetic posts through the normal database and both inference queues. It shows throughput, errors, ranked p50/p95/p99 charts, separate queue and inference tables for each classifier, and request-level events and traces. Clearing the run removes its test data.
- **LLM Summary** has its own eight-request load test, recent cache and failure counts, and a chart with queue, model load, prompt processing, and generation timings. Its results can be cleared independently.

### Automatic discussion summaries

- Opening a topic automatically produces up to three short bullets with emoji using Qwen3.5 4B through Ollama. The database stores a shared summary and reuses it until the topic’s posts change. Larger topics show the number of recent posts covered by the summary.

### Jetstream2 validation

- The deployed VM has 16 AMD EPYC Milan vCPUs and 58 GiB RAM. Qwen3.5 4B used six inference threads in a six-vCPU container. Ollama reported 100% CPU. Sampled container memory during testing was about 3.9 GiB.
- The first completed summary of 10 posts took 18.4 seconds after thread tuning. A repeat request from another account used the cache and returned in about 117 ms over HTTPS.
- All eight LLM test samples completed. Including queue time, p50 was 9.99 seconds and p95/p99 were both 15.00 seconds. With eight samples, both tail percentiles select the slowest request. The test bypassed the application summary cache, while Ollama could reuse model and prompt state.
- All 100 classifier test posts completed with an end-to-end p95 of 4.23 seconds. Deployment preserved 717 existing posts, both sets of analysis records, and the evaluation run. The test posts were cleared after verification.
