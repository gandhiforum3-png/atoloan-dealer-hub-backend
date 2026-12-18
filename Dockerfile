FROM python:3.15.3-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Unprivileged runtime user
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001

EXPOSE 8000

# --proxy-headers: take the client IP from X-Forwarded-For so the login throttle
# keys on real addresses — but only from proxies listed in FORWARDED_ALLOW_IPS
# (uvicorn reads that env var; default 127.0.0.1). Set it to the ingress
# controller's pod CIDR in the deployment. Never "*": any client could then
# forge its IP and dodge the per-IP throttle.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
