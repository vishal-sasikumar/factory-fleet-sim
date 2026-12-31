# Stage 1: build the C++ driver. The compiler stays out of the final image.
FROM python:3.12-slim-bookworm AS driver
RUN apt-get update \
    && apt-get install -y --no-install-recommends cmake g++ make \
    && rm -rf /var/lib/apt/lists/*
COPY cpp /app/cpp
RUN cmake -S /app/cpp -B /app/cpp/build -DBUILD_TESTS=OFF \
    && cmake --build /app/cpp/build

# Stage 2: the image that runs.
FROM python:3.12-slim-bookworm
WORKDIR /app
COPY requirements.txt .
# pytest is not needed here.
RUN grep '^pymodbus' requirements.txt > /tmp/packages.txt \
    && pip install --no-cache-dir -r /tmp/packages.txt
COPY src src
COPY --from=driver /app/cpp/build/station_driver cpp/build/station_driver
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1
# Do not run as root. /data holds the database.
RUN useradd fleet && mkdir /data && chown fleet /data
USER fleet
