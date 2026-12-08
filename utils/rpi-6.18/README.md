# 라즈베리파이 4, 커널 6.18에서 Nexmon CSI 사용하기

bcm43455c0용 테스트 구성이다. 6.18용 nexmon brcmfmac 드라이버
(`patches/driver/brcmfmac_6.18.y-nexmon`, 아직 seemoo-lab/nexmon에 없다:
https://github.com/XIYO/nexmon 의 master 브랜치를 사용한다)와 nexmon_csi 펌웨어
7.45.189를 쓴다. Raspberry Pi 4 Model B, Debian 13, 커널 `6.18.60+rpt-rpi-v8`에서
테스트했다.

영구적으로 설치되는 것은 없다. `/lib/modules`와 `/lib/firmware`는 건드리지
않는다. 스크립트는 테스트 디렉터리에서 `insmod`로 모듈을 로드하고,
`firmware_class.path`를 패치된 펌웨어가 있는 디렉터리로 지정한다. 또한 벤더
모듈용 `install` 규칙을 tmpfs인 `/run/modprobe.d`에 추가한다. 재부팅하거나
`restore.sh`를 실행하면 기본 드라이버와 펌웨어로 돌아간다.

## 파일

| 파일 | 실행 위치 | 하는 일 |
|---|---|---|
| `Dockerfile`, `build-fw.sh` | Docker가 있는 아무 호스트 | i386 Debian 컨테이너에서 CSI 펌웨어를 빌드한다 (nexmon/buildtools의 ARM 툴체인은 x86 바이너리이고, b43 도구는 Python 2가 필요하다) |
| `load.sh [FW_DIR]` | Pi | 로드된 brcmfmac을 테스트 빌드로 교체한다. `FW_DIR`을 주면 그 펌웨어를 쓴다 |
| `csi-start.sh <makecsiparams options>` | Pi | CSI 펌웨어로 `load.sh`를 실행하고, `wlan0`을 NetworkManager에서 떼어내고, CSI 추출기를 설정하고, `mon0`을 만든다 |
| `restore.sh` | Pi | 기본 드라이버와 펌웨어로 되돌리고 `wlan0`을 다시 관리 상태로 둔다 |

Pi용 스크립트는 다음 배치를 전제로 한다. 다른 디렉터리를 쓰려면
`NEXMON_TEST`를, 다른 바이너리를 쓰려면 `NEXUTIL`과 `MAKECSIPARAMS`를 설정한다.

```
~/nexmon-test/
  load.sh restore.sh csi-start.sh
  mod/brcmfmac.ko mod/brcmfmac-cyw.ko mod/brcmfmac-wcc.ko mod/brcmfmac-bca.ko
  fw-csi/brcm/brcmfmac43455-sdio.bin
  fw-csi/brcm/brcmfmac43455-sdio.raspberrypi,4-model-b.bin
  bin/nexutil bin/makecsiparams
```

## 1. 펌웨어 (Docker, 아무 호스트)

1~3단계의 명령은 nexmon과 nexmon_csi 클론이 나란히 있는 디렉터리
(`nexmon/`, `nexmon_csi/`)에서 실행한다.

빌드는 트리 안에 파일을 쓰므로, 이 저장소를
`patches/bcm43455c0/7_45_189/nexmon_csi`에 넣은 nexmon 임시 사본에서 실행한다.
`build-fw.sh`는 그 사본에 `DISABLE_STATISTICS`를 만든다. 이 파일이 없으면
wget이나 curl이 설치되어 있을 때 nexmon의 `statistics.mk`가 빌드 정보를
nexmon.org로 보낸다.

```bash
rsync -a --exclude .git nexmon/ /tmp/nx/
rsync -a --exclude .git nexmon_csi/ /tmp/nx/patches/bcm43455c0/7_45_189/nexmon_csi/
docker build --platform linux/386 -t nexmon-build-i386 nexmon_csi/utils/rpi-6.18
docker run --rm --platform linux/386 -v /tmp/nx:/work/nexmon \
  -e GIT_VERSION=$(git -C nexmon_csi rev-parse --short HEAD) nexmon-build-i386 \
  bash /work/nexmon/patches/bcm43455c0/7_45_189/nexmon_csi/utils/rpi-6.18/build-fw.sh
```

결과물은 `/tmp/nx/patches/bcm43455c0/7_45_189/nexmon_csi/brcmfmac43455-sdio.bin`이다.
Apple silicon에서는 컨테이너가 에뮬레이션으로 실행된다.

## 2. 드라이버와 도구 (Pi에서)

```bash
sudo apt install linux-headers-$(uname -r) build-essential
T=~/nexmon-test; mkdir -p $T/mod $T/bin $T/fw-csi/brcm
(cd nexmon/patches/driver/brcmfmac_6.18.y-nexmon &&
 make -C /lib/modules/$(uname -r)/build M=$PWD -j4 modules &&
 cp brcmfmac.ko cyw/brcmfmac-cyw.ko wcc/brcmfmac-wcc.ko bca/brcmfmac-bca.ko $T/mod/)
(cd nexmon/utilities/nexutil && make nexutil && cp nexutil $T/bin/)
(cd nexmon_csi/utils/makecsiparams && make && cp makecsiparams $T/bin/)
cp nexmon_csi/utils/rpi-6.18/{load,restore,csi-start}.sh $T/
# firmware from step 1: the driver asks for the board-specific name first
cp brcmfmac43455-sdio.bin $T/fw-csi/brcm/brcmfmac43455-sdio.bin
cp brcmfmac43455-sdio.bin "$T/fw-csi/brcm/brcmfmac43455-sdio.raspberrypi,4-model-b.bin"
```

`nexutil`은 `USE_VENDOR_CMD` 없이 빌드한다. nexmon 드라이버는 nexmon ioctl을
netlink로 전달하며, 이를 쓰려면 root 권한이 필요하다.

## 3. CSI 수집

`wlan0`이 아직 연결되어 있을 때 액세스 포인트의 BSSID, 채널, 대역폭을 확인한다.
`iw dev wlan0 link`는 BSSID를 보여 주고, `iw dev wlan0 info`는
"channel 36 (5180 MHz), width: 80 MHz"처럼 보여 주는데, 이는 `-c 36/80`에 해당한다.
그다음:

```bash
~/nexmon-test/csi-start.sh -c 36/80 -C 1 -N 1 -m <AP BSSID>
sudo tcpdump -i wlan0 -c 5 udp dst port 5500     # CSI packets arrive on wlan0
sudo nexmon_csi/utils/csi_motion/csi_motion.py --iface wlan0   # see ../csi_motion
~/nexmon-test/restore.sh                         # or reboot
```

`csi-start.sh`는 `wlan0`과 `mon0`만 바꾼다. `nmcli dev set wlan0 managed no`를
실행하므로, 펌웨어가 CSI 모드로 동작하는 동안 NetworkManager는 관여하지 않는다.
다른 인터페이스는 건드리지 않는다.

## 참고

- **CSI 실행 중에는 Wi-Fi가 끊긴다.** CSI 모드에서는 `wlan0`이 액세스 포인트에
  연결되어 있지 않다. Pi에는 이더넷 같은 다른 연결이 필요하다.
- **`firmware_class.path` 비우기.** `/sys/module/firmware_class/parameters/path`에
  빈 문자열을 쓰면 아무것도 바뀌지 않는다. tee가 0바이트를 쓰므로 기존 경로가
  그대로 남는다. 그래서 스크립트는 NUL 바이트를 쓰고, `restore.sh`는 경로가
  여전히 설정되어 있으면 경고한다.
- **예상 수신율.** 36/80에서 `-m <BSSID>`로 실행했을 때 펌웨어는 초당 약 35~40개의
  CSI 패킷을 보냈고, 3분 캡처 동안 누락은 없었다. 대부분은 주 20 MHz 대역의 레거시
  프레임이었다 (패킷 형식과 특이점은 ../csi_motion 참고).

## 라이선스

이 디렉터리의 스크립트와 Dockerfile는 [Apache License 2.0](LICENSE)을 따른다.
