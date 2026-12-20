# Putting ResearchPilot online (Render)

ResearchPilot needs a server that stays on and a disk that survives restarts: reports run for minutes in the
background, and accounts, reports, chats and the search index are files under `DATA_DIR`. Render gives both.
The repo has what it needs: `Dockerfile`, `.dockerignore` and `render.yaml` (a Render "blueprint").

`render.yaml` uses Render's **free plan**: $0, but it sleeps after 15 idle minutes (an uptime monitor calling
`/health` every 5 minutes keeps it awake) and it has no disk, so accounts, reports and chats are wiped on every
deploy or restart. The example reports are part of the code and always survive. To keep data, switch to the
Starter plan (about $7 a month) and uncomment the disk in `render.yaml`.

## First deploy

1. Push the code to GitHub (`aditya-bigstep/rag-chatbot`, branch `main`).
2. Sign in at <https://dashboard.render.com> with GitHub, and allow Render to see the `rag-chatbot` repo.
3. **New → Blueprint**, pick `aditya-bigstep/rag-chatbot`, branch `main`. Render reads `render.yaml`.
4. Render lists the variables marked `sync: false`. Fill them in from your local `.env`.
   - `APP_BASE_URL`: leave a placeholder for now, for example `https://researchpilot.onrender.com`.
   - Keys you do not use (for example `OPENAI_API_KEY`) can stay empty.
5. **Apply**. The first build takes about 5–10 minutes (it installs the packages and bakes in the embedding model).
6. When it shows **Live**, open the `.onrender.com` address at the top of the service page.
7. If the address differs from the placeholder, set `APP_BASE_URL` to it under **Environment** and save
   (Render redeploys). Password-reset links in e-mails use this address.

Any other setting from `.env` (for example `RESEARCH_MAX_SECTIONS`, `GUEST_REPORT_LIMIT`) can be added
under **Environment → Add Environment Variable**, or all at once with **Add from .env**.
Never commit `.env` itself.

## After that

- Every push to `main` deploys again automatically. Data on the disk is kept.
- **Logs**: the service's Logs tab. **Health**: `/health` should answer `{"status":"ok", ...}`.
- **Examples**: they ship with the code (`examples/reports/`). To add one, run a report locally, then
  `uv run python -m app.examples add <report id>`, commit and push.
- **Admin account**: `ADMIN_LOGIN` / `ADMIN_PASSWORD` sign in without an e-mail.
- **E-mail**: without `BREVO_API_KEY`, sign-up codes are only printed in the Logs tab, so real visitors cannot
  confirm their e-mail. Set the Brevo key, or rely on guest mode for the showcase.

## If something goes wrong

| Symptom | Fix |
|---|---|
| The service restarts with "Out of memory" in the events | Change `plan` to `standard` in `render.yaml` (or in Settings → Instance Type) |
| Reports never start, the logs mention an API key | A key is missing or wrong under Environment |
| Everyone is logged out after each deploy | The disk is not mounted: check Disks shows `/data`, and `DATA_DIR=/data` |
| Guests are refused "Too many guest sessions" | 20 guests an hour per network; raise `GUESTS_PER_HOUR` in `app/auth/service.py` if needed |

## Other hosts

The same `Dockerfile` runs on Railway or Fly.io: create a service from the repo, add a volume mounted at `/data`,
set `DATA_DIR=/data`, and copy the variables from `.env`. Run one instance only: running reports are tracked in
the server's memory.
