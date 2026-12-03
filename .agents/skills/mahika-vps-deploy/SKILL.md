---
name: mahika-vps-deploy
description: >-
  Safe deployment and verification runbook for the Mahika finance app on the Ubuntu VPS
  (/opt/kas-retro). Use whenever deploying commits from main, updating Python dependencies,
  or running database maintenance on the VPS.
---

# Mahika VPS Deploy Runbook

## Pre-Deploy Gate
1. Confirm all local unit & HTTP integration tests pass (`unittest discover -s tests -v`) and commits are pushed to `origin/main`.
2. Never overwrite `/opt/kas-retro/.env` or `/opt/kas-retro/data/`.
3. If performing any database cleanup or schema change, take a WAL-safe backup first via `FinanceDB.backup_database(reason=...)`.

## Deploy Steps (on VPS)
1. Pull latest `main` in source mirror:
   `sudo git -C /opt/kas-retro-src pull origin main && sudo git -C /opt/kas-retro-src log -1 --oneline`
2. Stop services and sync application files preserving ownership:
   `sudo systemctl stop kas-retro-web kas-retro-bot`
   `sudo cp -r /opt/kas-retro-src/app /opt/kas-retro-src/web /opt/kas-retro-src/tests /opt/kas-retro/`
   `sudo cp /opt/kas-retro-src/requirements.txt /opt/kas-retro-src/.env.example /opt/kas-retro-src/README.md /opt/kas-retro/`
   `sudo chown --reference=/opt/kas-retro/.env -R /opt/kas-retro/app /opt/kas-retro/web /opt/kas-retro/tests /opt/kas-retro/requirements.txt /opt/kas-retro/.env.example /opt/kas-retro/README.md`
3. Install new Python dependencies if `requirements.txt` changed:
   `sudo /opt/kas-retro/venv/bin/pip install -r /opt/kas-retro/requirements.txt`
4. Run the full test suite inside the VPS venv (must exit 0 before restarting):
   `cd /opt/kas-retro && sudo /opt/kas-retro/venv/bin/python -m unittest discover -s tests -v`
5. Start services and verify live health:
   `sudo systemctl start kas-retro-web kas-retro-bot && sleep 2 && systemctl is-active kas-retro-web kas-retro-bot`
   `curl -sS http://127.0.0.1:8765/api/health`
   `sudo journalctl -u kas-retro-bot -n 6 --no-pager`
