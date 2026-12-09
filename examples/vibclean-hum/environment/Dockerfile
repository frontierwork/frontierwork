FROM localhost/frontierwork/linux:24.04-9674ae663367

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/code/vibclean/
WORKDIR /root/code/vibclean
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
