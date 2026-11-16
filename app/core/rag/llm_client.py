"""
腾讯CodingPlan LLM客户端
支持glm-5对话模型
"""
from typing import List, Dict, Any, Optional
import json
import httpx
import logging

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class TencentLLMClient:
    # 最近一次调用的 usage（prompt/completion/total tokens）。流式与非流式都会写这里，
    # 由调用方在落库时读取——返回值保持是纯文本，不改变现有调用方签名。
    last_usage: dict = {}
    """腾讯CodingPlan LLM客户端"""

    def __init__(self):
        settings = get_settings()
        # 不缓存这几个值：平台配置热加载改的是 Settings 单例的字段，
        # 在 __init__ 里存一份会让「改了没生效」（单例变了、客户端还是老值）。

    async def chat_completion(
        self,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        stream: bool = False
    ) -> str:
        """
        对话补全

        Args:
            messages: 消息列表 [{"role": "user", "content": "..."}]
            temperature: 温度参数
            max_tokens: 最大token数
            stream: 是否流式输出

        Returns:
            生成的文本
        """
        s = get_settings()      # 每次调用现读，热加载才生效
        temperature = temperature if temperature is not None else s.LLM_TEMPERATURE
        max_tokens = max_tokens or s.LLM_MAX_TOKENS

        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(
                    f"{s.LLM_API_ENDPOINT}/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {s.OPENAI_API_KEY}",
                        "Content-Type": "application/json"
                    },
                    json={
                        "model": s.LLM_MODEL,
                        "messages": messages,
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                        "stream": stream
                    }
                )

                if response.status_code == 200:
                    data = response.json()
                    content = data['choices'][0]['message']['content']
                    u = data.get("usage") or {}
                    self.last_usage = {
                        "prompt_tokens": int(u.get("prompt_tokens") or 0),
                        "completion_tokens": int(u.get("completion_tokens") or 0),
                        "total_tokens": int(u.get("total_tokens") or 0),
                        "model": data.get("model") or "",
                        "stream": False,
                    }
                    logger.info("✅ LLM生成成功: %s 字符, tokens=%s",
                                len(content), self.last_usage["total_tokens"])
                    return content
                else:
                    logger.error(f"❌ LLM调用失败: {response.status_code} - {response.text}")
                    return f"LLM调用失败: {response.status_code}"

        except Exception as e:
            logger.error(f"❌ LLM调用异常: {e}")
            return f"LLM调用异常: {str(e)}"

    async def generate_answer(
        self,
        question: str,
        context: str,
        system_prompt: Optional[str] = None
    ) -> str:
        """
        基于上下文生成答案（RAG场景）

        Args:
            question: 用户问题
            context: 检索到的上下文
            system_prompt: 系统提示词

        Returns:
            生成的答案
        """
        if not system_prompt:
            system_prompt = """你是一个专业的 DevOps/SRE 运维助手，只依据提供的知识库资料回答。
要求：
1. 只能使用资料里的信息；资料没写的内容，直接说「知识库中没有相关资料」，不要补充常识或猜测
2. 每一条结论后面标注来源编号，例如 [1]、[2]；没有来源支撑的句子不要写
3. 回答要简洁、可操作：步骤按顺序编号，命令用代码块
4. 不要把资料的原文整段粘贴回来，用你自己的话概括后给出结论
5. 资料之间互相矛盾时，指出矛盾并说明各自出处，不要替用户选一个"""

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"知识库内容：\n{context}\n\n用户问题：{question}"}
        ]

        return await self.chat_completion(messages)


    async def stream_answer(self, question: str, context: str,
                            system_prompt: Optional[str] = None):
        """流式生成：逐块 yield 文本片段。

        与 generate_answer 用同一套 system prompt —— 引用编号的要求不能两条路径不一样，
        否则流式和不流式给出的答案风格会互相打架。
        """
        if not system_prompt:
            system_prompt = (
                "你是一个专业的 DevOps/SRE 运维助手，只依据提供的知识库资料回答。" + chr(10) +
                "要求：" + chr(10) +
                "1. 只能使用资料里的信息；资料没写的内容，直接说「知识库中没有相关资料」" + chr(10) +
                "2. 每一条结论后面标注来源编号，例如 [1]、[2]" + chr(10) +
                "3. 步骤按顺序编号，命令用代码块" + chr(10) +
                "4. 不要把资料整段粘贴回来，用你自己的话概括")
        s = get_settings()
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "知识库内容：" + chr(10) + context + chr(10) + chr(10) + "用户问题：" + question},
        ]
        self.last_usage = {}
        try:
            async with httpx.AsyncClient(timeout=180.0) as client:
                async with client.stream(
                    "POST",
                    f"{s.LLM_API_ENDPOINT}/v1/chat/completions",
                    headers={"Authorization": f"Bearer {s.OPENAI_API_KEY}",
                             "Content-Type": "application/json"},
                    json={"model": s.LLM_MODEL, "messages": messages,
                          "temperature": s.LLM_TEMPERATURE, "max_tokens": s.LLM_MAX_TOKENS,
                          "stream": True,
                          # 让服务端在最后一个空 choices 的 chunk 里回 usage；
                          # 不带这个参数时流式调用的 token 数永远统计不到（账单只能靠估）
                          "stream_options": {"include_usage": True}},
                ) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode("utf-8", "ignore")[:200]
                        logger.error("流式生成失败 %s: %s", resp.status_code, body)
                        yield f"（模型调用失败：HTTP {resp.status_code}）"
                        return
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            break
                        try:
                            chunk = json.loads(payload)
                        except json.JSONDecodeError:
                            continue
                        # usage 尾包的 choices 是空数组，必须先取 usage 再判空
                        u = chunk.get("usage")
                        if u:
                            self.last_usage = {
                                "prompt_tokens": int(u.get("prompt_tokens") or 0),
                                "completion_tokens": int(u.get("completion_tokens") or 0),
                                "total_tokens": int(u.get("total_tokens") or 0),
                                "model": chunk.get("model") or "",
                                "stream": True,
                            }
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = (choices[0].get("delta") or {}).get("content")
                        if delta:
                            yield delta
        except Exception as exc:                  # noqa: BLE001
            logger.error("流式生成异常：%s", exc)
            yield f"（生成中断：{type(exc).__name__}）"


# 全局LLM客户端实例
llm_client: TencentLLMClient = None


def get_llm_client() -> TencentLLMClient:
    """获取LLM客户端实例"""
    global llm_client
    if llm_client is None:
        llm_client = TencentLLMClient()
    return llm_client
