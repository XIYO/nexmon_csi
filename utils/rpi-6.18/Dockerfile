# i386 build environment for the nexmon firmware patches (see build-fw.sh).
# The ARM toolchain in nexmon/buildtools is a 32-bit x86 binary, and the b43
# ucode tools need Python 2 (b43-beautifier) and g++ (the b43-asm front end runs
# "gcc -E -x c++"). Debian bullseye is the last release with python2; it is
# EOL, so packages come from archive.debian.org.
FROM --platform=linux/386 debian:bullseye-slim
RUN printf '%s\n' \
      'deb http://archive.debian.org/debian bullseye main' \
      'deb http://archive.debian.org/debian bullseye-updates main' \
      'deb http://archive.debian.org/debian-security bullseye-security main' \
      > /etc/apt/sources.list \
    && apt-get -o Acquire::Check-Valid-Until=false update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       make gawk qpdf flex libfl-dev bison xxd gcc g++ libc6-dev libstdc++6 bc file python2 patch \
    && ln -sf /usr/bin/python2 /usr/bin/python \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /work/nexmon
