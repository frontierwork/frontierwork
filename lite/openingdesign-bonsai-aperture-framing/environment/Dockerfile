FROM localhost/frontierwork/linux:24.04-b4130909a887

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/projects/milwaukee-framing/
WORKDIR /root/projects/milwaukee-framing
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
