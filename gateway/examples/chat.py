"""Stream one answer through the gateway with the official OpenAI SDK.

python examples/chat.py "Why is the sky blue?" cheap
"""

import sys

from openai import APIError, OpenAI

question = sys.argv[1] if len(sys.argv) > 1 else "Say hello in five words."
alias = sys.argv[2] if len(sys.argv) > 2 else "cheap"

# The gateway has no caller keys yet, but the SDK insists on a value.
client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed-yet", max_retries=0)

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
