FROM alexxit/go2rtc:1.11.0
RUN pip install --no-cache-dir "aiohttp==3.14.5"
COPY server.py /app/server.py
COPY www /app/www
WORKDIR /app
ENTRYPOINT ["/sbin/tini", "--"]
CMD ["python3", "-u", "/app/server.py"]
