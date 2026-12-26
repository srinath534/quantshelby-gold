FROM python:3.11-slim

# Install g++ for C++20 low-latency core compilation
RUN apt-get update && apt-get install -y --no-install-recommends g++ && rm -rf /var/lib/apt/lists/*

# Hugging Face Spaces runs containers as non-root UID 1000
RUN useradd -m -u 1000 user
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=user:user . .

# Compile C++20 -O3 Low-Latency Risk & Microstructure Engine
RUN g++ -O3 -std=c++20 -shared -fPIC cpp_core/quantshelby_core.cpp -o cpp_core/libquantshelby_core.so \
    && mkdir -p /app/data \
    && chown -R user:user /app

USER user

ENV QUANTSHELBY_NO_BROWSER=1 \
    QUANTSHELBY_GOLD_HOST=0.0.0.0 \
    PORT=7860

EXPOSE 7860

CMD ["sh", "-c", "uvicorn server:app --host 0.0.0.0 --port ${PORT:-7860}"]
