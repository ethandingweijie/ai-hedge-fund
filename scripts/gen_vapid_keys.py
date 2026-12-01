"""Generate the VAPID key pair for web push (owner, 2026-12-02).

    python scripts/gen_vapid_keys.py

Prints VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY. Put BOTH on Railway, on the web service (ai-hedge-fund) AND the
worker (it sends the filing pushes). Keep the private key secret; changing the pair later invalidates every
existing browser subscription (users would have to switch push on again).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.backend.services.web_push import generate_keys  # noqa: E402

pub, priv = generate_keys()
print(f"VAPID_PUBLIC_KEY={pub}")
print(f"VAPID_PRIVATE_KEY={priv}")
