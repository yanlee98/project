import os
from volcenginesdkarkruntime import Ark


client = Ark(api_key=os.environ.get("ARK_API_KEY","1f70c7d1-384a-4246-b9b0-8f4053f7f478"))

if __name__ == "__main__":
    resp = client.content_generation.tasks.get(
        task_id="cgt-20260107152926-xh2zp",
    )
    print(resp)