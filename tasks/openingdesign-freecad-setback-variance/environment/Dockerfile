FROM localhost/frontierwork/linux:24.04-6f119d02e75f

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/projects/randolph-variance/
WORKDIR /root/projects/randolph-variance
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
