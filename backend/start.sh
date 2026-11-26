#!/bin/sh
# Starts the optional virtual display + VNC (localhost only) for the live
# browser view, then the API. With LIVE_VIEW_ENABLED unset this just runs uvicorn.
if [ "$LIVE_VIEW_ENABLED" = "true" ] || [ "$LIVE_VIEW_ENABLED" = "1" ]; then
  export DISPLAY=:99
  Xvfb :99 -screen 0 1600x1200x24 -nolisten tcp &
  sleep 1
  x11vnc -display :99 -localhost -rfbport "${LIVE_VNC_PORT:-5900}" -forever -shared -nopw -quiet &
fi
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
