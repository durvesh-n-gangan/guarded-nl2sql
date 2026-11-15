#!/bin/sh
# Private MySQL server for this project only (PLAN.md §4.5b), run as the current user.
# No sudo: it uses the installed MySQL binaries with its own data folder, and listens only on
# 127.0.0.1:3307 and a socket in that folder. The system MySQL (start-mysql, port 3306) is not
# touched. Stop it before long model runs so it uses no memory.
#
#   scripts/mysql_local.sh start | stop | status
set -eu

MYSQL_HOME=/usr/local/mysql
STATE="${NL2SQL_MYSQL_DIR:-$HOME/.local/share/nl2sql/mysql}"
DATA="$STATE/data"
SOCK="$STATE/mysql.sock"
PIDFILE="$STATE/mysqld.pid"
PORT=3307

running() { [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; }

case "${1:-status}" in
start)
  if running; then echo "already running (pid $(cat "$PIDFILE"))"; exit 0; fi
  [ -d "$DATA/mysql" ] || { echo "no data folder at $DATA; initialise it first"; exit 1; }
  chmod 700 "$STATE"  # socket, logs and keys are only reachable by this user
  nohup "$MYSQL_HOME/bin/mysqld" --no-defaults --basedir="$MYSQL_HOME" --datadir="$DATA" \
    --socket="$SOCK" --port="$PORT" --bind-address=127.0.0.1 --mysqlx=OFF \
    --pid-file="$PIDFILE" --log-error="$STATE/mysqld.err" \
    --innodb-buffer-pool-size=64M --performance-schema=OFF \
    --disable-log-bin --event-scheduler=OFF --skip-name-resolve --local-infile=0 \
    >/dev/null 2>&1 &
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    if [ -S "$SOCK" ]; then echo "started on 127.0.0.1:$PORT (socket $SOCK)"; exit 0; fi
    sleep 0.5
  done
  echo "did not start; see $STATE/mysqld.err"; exit 1
  ;;
stop)
  if ! running; then echo "not running"; exit 0; fi
  kill "$(cat "$PIDFILE")"
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    running || { echo "stopped"; exit 0; }
    sleep 0.5
  done
  echo "still running after 10 s"; exit 1
  ;;
status)
  if running; then echo "running (pid $(cat "$PIDFILE"), 127.0.0.1:$PORT)"; else echo "not running"; fi
  ;;
*)
  echo "usage: $0 start | stop | status"; exit 2
  ;;
esac
