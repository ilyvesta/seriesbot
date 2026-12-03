FROM python:3.12-slim AS wheels
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
# TgCrypto 1.2.5 predates CPython 3.12 wheels. Build its C extension here;
# keep the compiler and headers out of the runtime image.
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY requirements.txt .
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
COPY --from=wheels /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels -r requirements.txt \
    && python -c 'import tgcrypto; d=bytes(32); k=bytes(32); iv=bytes(32); assert tgcrypto.ige256_decrypt(tgcrypto.ige256_encrypt(d,k,iv),k,iv)==d' \
    && rm -rf /wheels
COPY . .
EXPOSE 10000
CMD ["python", "app.py"]
