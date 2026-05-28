# Cron Setup Guide

## WSL Cron Configuration

### 1. Install and start cron in WSL
```bash
sudo apt-get install cron
sudo service cron start

# Auto-start cron when WSL launches
# Add to ~/.bashrc or ~/.profile:
sudo service cron start > /dev/null 2>&1
```

### 2. Set up the cron jobs
```bash
crontab -e
```

Add these lines (adjust PROJECT_DIR to your actual path):
```cron
# ── Autonomous Trading Agent ───────────────────────────────────────────────
# All times are ET (UTC-5 in winter, UTC-4 in summer)
# Adjust offset: if your WSL clock is UTC, add 5 hours (or 4 in DST)

# Premarket: 7:00 ET = 12:00 UTC (non-DST)
0 12 * * 1-5 /bin/bash /mnt/d/Study/agents/trader/cron_runner.sh premarket >> /mnt/d/Study/agents/trader/logs/cron.log 2>&1

# Market open: 9:30 ET = 14:30 UTC
30 14 * * 1-5 /bin/bash /mnt/d/Study/agents/trader/cron_runner.sh market_open >> /mnt/d/Study/agents/trader/logs/cron.log 2>&1

# Midday: 12:00 ET = 17:00 UTC
0 17 * * 1-5 /bin/bash /mnt/d/Study/agents/trader/cron_runner.sh midday >> /mnt/d/Study/agents/trader/logs/cron.log 2>&1

# Market close: 16:00 ET = 21:00 UTC
0 21 * * 1-5 /bin/bash /mnt/d/Study/agents/trader/cron_runner.sh market_close >> /mnt/d/Study/agents/trader/logs/cron.log 2>&1

# Weekly review: Friday 16:30 ET = 21:30 UTC
30 21 * * 5 /bin/bash /mnt/d/Study/agents/trader/cron_runner.sh weekly >> /mnt/d/Study/agents/trader/logs/cron.log 2>&1
```

**DST adjustment**: In summer (EDT, UTC-4), subtract 1 hour from all UTC times above.

### 3. Verify cron is running
```bash
# Check service
sudo service cron status

# Verify jobs are registered
crontab -l

# Watch logs in real-time
tail -f /mnt/d/Study/agents/trader/logs/cron.log
```

### 4. Test a phase manually
```bash
cd /mnt/d/Study/agents/trader
chmod +x cron_runner.sh
./cron_runner.sh premarket
```

---

## Environment Setup

### Required environment variables (.env file)
```bash
# /mnt/d/Study/agents/trader/.env
# NEVER commit this file to git

ALPACA_API_KEY=PKxxxxxxxxxxxxxxxxxxxxxxxx
ALPACA_API_SECRET=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx

# Optional
NEWSAPI_KEY=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

### Python dependencies
```bash
pip install yfinance feedparser requests pyyaml
```

### Claude CLI
```bash
# Claude CLI must be installed and authenticated
claude --version
```

---

## WSL Persistence

WSL stops when Windows sleeps/restarts. For reliable cron:

**Option A: Windows Task Scheduler as outer trigger**
```powershell
# PowerShell — create Windows task that keeps WSL cron alive
# Run at startup
schtasks /create /tn "WSL-Cron" /tr "wsl -e sudo service cron start" /sc onstart /ru SYSTEM
```

**Option B: Windows Task Scheduler calls the script directly**
```powershell
# Create tasks in Windows Task Scheduler instead of cron
# Action: wsl -e /bin/bash /mnt/d/Study/agents/trader/cron_runner.sh premarket
# Trigger: Daily at the appropriate time
```

**Option C: Linux VPS (recommended for production)**
A $6/month VPS (Hetzner, DigitalOcean) never sleeps.
Copy the project and run cron there.
Use `rsync` to sync reports back to local machine.

---

## Holiday Calendar

The agent runs Mon–Fri by default. NYSE is closed on:
- New Year's Day, MLK Day, Presidents Day, Good Friday, Memorial Day,
  Juneteenth, Independence Day, Labor Day, Thanksgiving, Christmas

Add a holiday check to `cron_runner.sh` if desired:
```bash
# Early exit on market holidays
MARKET_OPEN=$(python3 -c "
import datetime
holidays = ['2026-01-01', '2026-01-15', '2026-02-19', '2026-03-29',
            '2026-05-27', '2026-06-19', '2026-07-04', '2026-09-02',
            '2026-11-28', '2026-12-25']
today = datetime.date.today().isoformat()
print('closed' if today in holidays else 'open')
")
if [ "$MARKET_OPEN" = "closed" ]; then
    log "Market holiday — skipping"
    exit 0
fi
```
