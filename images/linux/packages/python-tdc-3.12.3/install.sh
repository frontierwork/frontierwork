apt-get update
apt-get install -y --no-install-recommends \
  python3-tk=3.12.3-0ubuntu1 \
  python3-matplotlib=3.6.3-1ubuntu5 \
  python3-numpy=1:1.26.4+ds-6ubuntu1 \
  python3-pil=10.2.0-1ubuntu1.5 \
  python3-serial=3.5-2
rm -rf /var/lib/apt/lists/*
