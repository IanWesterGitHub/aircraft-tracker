#!/usr/bin/env python3
"""
One-off test: posts a single real tweet using the same post_to_x()
function the tracker uses, so we can confirm your credentials and the
posting endpoint actually work - without waiting for a real aircraft
event, and without needing POST_TO_X switched on.

Costs one real post at X's API rates. Run it once, check the result,
then delete the post it creates.
"""

import sys
from x_poster import post_to_x, x_credentials_present

if __name__ == "__main__":
    if not x_credentials_present():
        print("Missing one or more of X_API_KEY / X_API_SECRET / "
              "X_ACCESS_TOKEN / X_ACCESS_TOKEN_SECRET - check the "
              "environment variables are actually set on the container.")
        sys.exit(1)

    text = "Test post from aircraft tracker setup - please ignore."
    print(f"Posting: {text}")

    try:
        result = post_to_x(text, media_path=None)
        print("Success. Response:")
        print(result)
    except Exception as exc:
        print(f"Failed: {exc}")
        # If this is an HTTP error, the response body usually has the
        # real reason (permissions, wrong environment, bad token, etc)
        response = getattr(exc, "response", None)
        if response is not None:
            print(f"Response body: {response.text}")
