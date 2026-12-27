"""Stream one answer through the gateway with the official OpenAI SDK.

Set GATEWAY_API_KEY to a team's key first, then run:

python examples/chat.py "Why is the sky blue?" cheap
"""

import os
import sys

from openai import APIError, OpenAI

question = sys.argv[1] if len(sys.argv) > 1 else "Say hello in five words."
alias = sys.argv[2] if len(sys.argv) > 2 else "cheap"

api_key = os.environ.get("GATEWAY_API_KEY")
if not api_key:
    sys.exit("Set GATEWAY_API_KEY to a team's key. docs/setup.md shows how to create one.")
client = OpenAI(base_url="http://localhost:8000/v1", api_key=api_key, max_retries=0)

try:
    stream = client.chat.completions.create(
        model=alias, messages=[{"role": "user", "content": question}], stream=True
    )
    model = None
    for chunk in stream:
        model = chunk.model
        print(chunk.choices[0].delta.content or "", end="", flush=True)
    print(f"\n\n[answered by {model}]")
except APIError as error:
    sys.exit(f"Request failed: {error}")
