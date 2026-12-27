"""Local entry point for the CRM API and the optional web directory."""
import os

import uvicorn

from api.rest import app

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("CRM_DEV_PORT", "8784")))
