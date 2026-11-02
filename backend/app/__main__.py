"""Start the API:  python -m app

Binds to loopback only. Access logging is off because the OAuth callback URL carries a
one-time authorization code and we don't want it in any log.
"""

import uvicorn

from app.config import get_settings

if __name__ == "__main__":
    s = get_settings()
    uvicorn.run("app.main:app_factory", factory=True, host="127.0.0.1", port=s.port, access_log=False)
