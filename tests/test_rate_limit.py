"""每用户限流：问答按分钟、入库按小时，0 = 不限制。

限流的价值不在「挡住攻击」，而在「挡住手滑」：一个写错的 for 循环就能把模型额度烧光，
症状只是账单变高，没人会在第一现场想到是缺闸门。
"""
import pytest

from app.api import rate_limit

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def _clean():
    rate_limit.reset()
    yield
    rate_limit.reset()


async def test_query_is_limited_per_user(client, offline_rag, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "RATE_LIMIT_QUERY_PER_MIN", 2)
    body = {"question": "zzz", "top_k": 1, "min_score": 0.99}  # 高阈值 → 拒答，不调模型
    headers = {"X-User-Id": "7001"}

    first = await client.post("/api/query", json=body, headers=headers)
    second = await client.post("/api/query", json=body, headers=headers)
    third = await client.post("/api/query", json=body, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert third.status_code == 429
    assert "每分钟最多 2 次" in third.json()["message"]
    assert int(third.headers["Retry-After"]) > 0


async def test_other_user_and_get_are_not_blocked(client, offline_rag, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "RATE_LIMIT_QUERY_PER_MIN", 1)
    body = {"question": "zzz", "top_k": 1, "min_score": 0.99}

    assert (await client.post("/api/query", json=body, headers={"X-User-Id": "7002"})).status_code == 200
    # 同一用户超限
    assert (await client.post("/api/query", json=body, headers={"X-User-Id": "7002"})).status_code == 429
    # 另一个用户不受影响：限流按身份计，不是全局计数器
    assert (await client.post("/api/query", json=body, headers={"X-User-Id": "7003"})).status_code == 200
    # GET 一律放行：列表页反复刷新不该被当成滥用（这里故意选 /documents，
    # 它的 POST 属于入库桶、是被限流的，GET 不受影响才说明「按方法放行」生效）
    assert (await client.get("/api/documents", params={"page": 1, "size": 1})).status_code == 200


async def test_zero_means_unlimited(client, offline_rag, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "RATE_LIMIT_QUERY_PER_MIN", 0)
    body = {"question": "zzz", "top_k": 1, "min_score": 0.99}
    for _ in range(4):
        resp = await client.post("/api/query", json=body, headers={"X-User-Id": "7004"})
        assert resp.status_code == 200
