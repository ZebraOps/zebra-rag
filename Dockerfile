# ZebraRAG 服务镜像。
#
# 为什么单阶段：依赖里没有需要编译的 C 扩展（asyncpg / psycopg2-binary 都是轮子），
# 多阶段只会让构建更慢。真要瘦身时再拆。
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai \
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn

# 不装 curl / tzdata：健康检查由宿主机（脚本/CI）打，镜像里不需要客户端；
# 少一层 apt 就少一次 deb.debian.org 的几十秒等待（国内直连很慢）。
# TZ 已通过 ENV 指定，slim 镜像自带 tzdata 时区名可用。

WORKDIR /app

# 先装依赖再拷代码：改代码时这一层能命中缓存，重建从 80s 降到几秒
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

EXPOSE 4124

# 不用 --reload：容器里跑的是产线形态，热重载只属于本机开发
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "4124"]
