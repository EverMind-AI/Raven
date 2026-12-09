FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c
ENV PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
RUN sed -i -e 's@http://deb.debian.org@https://deb.debian.org@g' \
    -e 's/ bookworm-updates//' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Languages=none -o Acquire::Retries=1 -o Acquire::https::Timeout=30 update \
    && apt-get -o Acquire::Retries=1 -o Acquire::https::Timeout=30 install -y --no-install-recommends libreoffice-calc fonts-liberation \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /requirements.txt
RUN python -m pip install --no-cache-dir --require-hashes -r /requirements.txt
COPY worker.py /worker.py
USER 65534:65534
WORKDIR /tmp
ENTRYPOINT ["python", "-u", "/worker.py"]
