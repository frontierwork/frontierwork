FROM localhost/frontierwork/linux:24.04-2637eaf3ce3c

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/code/build123d/
WORKDIR /root/code/build123d
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
