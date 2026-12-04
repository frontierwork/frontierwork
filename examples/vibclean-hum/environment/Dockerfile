FROM localhost/frontierwork/linux:24.04-c2894e3a4770

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/code/vibclean/
WORKDIR /root/code/vibclean
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
