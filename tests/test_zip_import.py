"""ZIP 批量导入：嵌套目录要展开、同内容只入库一次。

为什么单独测这两件：导入是「静默出错」的高发区——文件悄悄漏导、或同一篇 SOP 导成两篇，
接口都返回 200，只有检索时才表现为「两条几乎一样的块互相挤占 top_k」。
"""
import io
import zipfile

import pytest

from app.models import Document

pytestmark = pytest.mark.anyio

ZIP_CONTENT = {
    "db/redis-backup.md": "# Redis 备份\n\n每天 03:00 BGSAVE，验证 rdb_last_bgsave_status:ok。",
    "db/redis-backup-copy.md": "# Redis 备份\n\n每天 03:00 BGSAVE，验证 rdb_last_bgsave_status:ok。",  # 与上同文
    "k8s/rollout-restart.md": "# K8s 滚动重启\n\nkubectl rollout restart deploy/x，再 rollout status。",
}


def _zip_bytes(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


async def test_zip_expands_nested_dirs_and_skips_duplicates(db_session, client, offline_rag):
    from factories import make_collection

    coll = await make_collection(db_session, "kb-zip")

    resp = await client.post(
        "/api/documents/upload-zip",
        data={"collection_id": str(coll.collection_id), "doc_type": "sop"},
        files={"file": ("batch.zip", _zip_bytes(ZIP_CONTENT), "application/zip")},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["total"] == 3
    # 嵌套目录里的两个不同文件都要进来，同文副本要被挡掉
    assert data["ok"] == 2
    assert data["duplicates"] == 1
    assert {r["file"] for r in data["results"] if r["ok"]} == {
        "db/redis-backup.md", "k8s/rollout-restart.md"
    }


async def test_zip_skips_content_already_in_collection(db_session, client, offline_rag):
    from factories import make_collection

    coll = await make_collection(db_session, "kb-zip-2")
    payload = _zip_bytes({"one.md": "# 标题\n\n正文内容相同。"})

    first = await client.post(
        "/api/documents/upload-zip",
        data={"collection_id": str(coll.collection_id)},
        files={"file": ("a.zip", payload, "application/zip")},
    )
    assert first.json()["data"]["ok"] == 1

    # 同一个包再导一次：一条都不该新增，而且要说清楚撞的是哪一篇
    second = await client.post(
        "/api/documents/upload-zip",
        data={"collection_id": str(coll.collection_id)},
        files={"file": ("a.zip", payload, "application/zip")},
    )
    data = second.json()["data"]
    assert data["ok"] == 0
    assert data["duplicates"] == 1
    assert "已跳过" in data["results"][0]["error"]

    rows = await db_session.execute(
        Document.__table__.select().where(Document.collection_id == coll.collection_id)
    )
    assert len(rows.fetchall()) == 1
