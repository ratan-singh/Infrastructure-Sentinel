#!/bin/bash
# Dashboard smoke test in headless Chrome against a throwaway Sentinel on loopback (S5).
# Needs Google Chrome and Node 22+. Creates everything under a temporary directory; touches nothing else.
#   scripts/ui_smoke.sh [WORK_DIR]
set -euo pipefail
cd "$(dirname "$0")/.."
W=${1:-$(mktemp -d)}
mkdir -p "$W/data" "$W/www"
chmod 700 "$W/data"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
[ -x "$CHROME" ] || CHROME=$(command -v google-chrome || command -v chromium)
S=.venv/bin/sentinel
CORE=8797 SVC=8798 HOOK=8799 AI=8800 CDP=9333
cat > "$W/s.env" <<ENV
SENTINEL_DATA_DIR=$W/data
SENTINEL_PORT=$CORE
SENTINEL_EVALUATE_EVERY_S=2
SENTINEL_INCIDENT_CRITICAL_AFTER_S=0
SENTINEL_CHECK_ALLOWLIST=127.0.0.1
SENTINEL_AI_ENABLED=true
SENTINEL_AI_KEY_FILE=$W/ai.key
SENTINEL_AI_BASE_URL=http://127.0.0.1:$AI/v1
ENV
echo "sk-ui-smoke-not-a-real-key" > "$W/ai.key"
chmod 600 "$W/ai.key"
chmod 600 "$W/s.env"
E="--env-file $W/s.env"
$S $E db migrate >/dev/null
$S $E token create --name ui-smoke --scope admin --token-file "$W/admin.token" >/dev/null
echo ok > "$W/www/index.html"
cat > "$W/hook.py" <<'PY'
import http.server, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
PY
# A stand-in for the AI provider (S7): answers every request with one fact citing E1.
cat > "$W/ai.py" <<'PY'
import http.server, json, sys
ANSWER = {"summary": "Mock answer from the smoke test.", "facts": [{"text": "The first evidence item.", "evidence": ["E1"]}],
          "hypotheses": [{"text": "A mock cause.", "likelihood": "medium", "evidence": ["E1"]}],
          "next_steps": [{"text": "Look at the evidence."}]}
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = json.dumps({"choices": [{"message": {"content": json.dumps(ANSWER)}}], "usage": {"total_tokens": 42}}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
PY
pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT
python3 -m http.server --bind 127.0.0.1 $SVC --directory "$W/www" >/dev/null 2>&1 & pids+=($!)
python3 -I "$W/hook.py" $HOOK & pids+=($!)
python3 -I "$W/ai.py" $AI & pids+=($!)
$S $E serve > "$W/serve.log" 2>&1 & pids+=($!)
"$CHROME" --headless=new --remote-debugging-port=$CDP --user-data-dir="$W/chrome" --no-first-run \
  --no-default-browser-check --disable-gpu --disable-extensions about:blank >/dev/null 2>&1 & pids+=($!)
for _ in $(seq 50); do curl -s -o /dev/null "http://127.0.0.1:$CORE/api/v1/health" && curl -s -o /dev/null "http://127.0.0.1:$CDP/json/version" && break; sleep 0.2; done
node scripts/ui_smoke.mjs --base "http://127.0.0.1:$CORE" --token-file "$W/admin.token" --chrome-port $CDP \
  --service-port $SVC --hook-port $HOOK --shots "$W/shots"
echo "server errors: $(grep -c '"level": "ERROR"' "$W/serve.log" || true); screenshots: $W/shots"
