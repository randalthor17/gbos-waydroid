#!/system/bin/sh
# gb-helpers: GBOS's small always-on Java helpers in ONE process (one ART VM instead of three, ~70 MB less memory):
#   waydroidplatform (lineageos.waydroid.IPlatform + IUserMonitor for user 10),
#   the Continue On bridge (CompanionDeviceManager RawTransport to the host, 192.168.240.1:8095),
#   the eth1 network hold (keeps Android's LAN network alive; gb-lan.sh applies its address).
# Each runs on its own supervised thread (android/gb_helpers/src/com/gbos/helpers/Main.java).
JAR=/system/etc/gb-helpers.jar
[ -f "$JAR" ] || exit 0
HOST="${GB_BRIDGE_IP:-192.168.240.1}"
PORT="${GB_CONTINUITY_PORT:-8095}"
exec env CLASSPATH="$JAR" app_process -Xmx32m -XX:HeapTargetUtilization=0.75 -XX:HeapMaxFree=4m -XX:HeapMinFree=512k /system/bin com.gbos.helpers.Main \
    --platform \
    --continuity "$HOST" "$PORT" 10 \
    --hold eth1 /data/local/tmp/gb-lan.conf
