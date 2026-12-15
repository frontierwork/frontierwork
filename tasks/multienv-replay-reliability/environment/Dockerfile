FROM localhost/frontierwork/linux:24.04-c3367aaeaab9

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/code/replay-eval/
WORKDIR /root/code/replay-eval
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
