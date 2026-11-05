"""统一的错误响应构造

响应体约定始终是 ``{code, message, data}``；错误场景下 ``code`` 必须与真实 HTTP
状态码一致。原来的写法是「HTTP 200 + body 里 code:404」，网关、MCP 客户端和
前端的 4xx 分支全都不会触发，调用方只能靠解析 body 才知道失败。
"""
from fastapi.responses import JSONResponse


def error_response(status_code: int, message: str) -> JSONResponse:
    """构造 {code,message,data} 信封，并带上真实 HTTP 状态码"""
    return JSONResponse(
        status_code=status_code,
        content={"code": status_code, "message": message, "data": None},
    )
