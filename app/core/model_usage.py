"""按请求统计模型调用次数和供应商返回的用量，不保存对话文本。"""

from langchain_core.callbacks import BaseCallbackHandler


class ModelUsage(BaseCallbackHandler):
    """每次问数使用独立的计数器。"""

    run_inline = True

    def __init__(self):
        self.calls = 0
        self.tokens = 0
        self.reported = 0

    def on_chat_model_start(self, serialized, messages, **kwargs):
        self.calls += len(messages)

    def on_llm_end(self, response, **kwargs):
        for generations in response.generations:
            if generations:
                usage = getattr(
                    getattr(generations[0], "message", None), "usage_metadata", None
                )
                if usage:
                    self.tokens += usage.get("total_tokens", 0)
                    self.reported += 1
