FROM localhost/frontierwork/linux:24.04-fe2aafb3a78a

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/code/slime/
WORKDIR /root/code/slime
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
