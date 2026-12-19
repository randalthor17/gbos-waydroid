#!/system/bin/sh
# Bluetooth HCI HAL launcher (replaces the stock service definition of vendor.bluetooth-1-1 from zzz-googlebook-waydroid.rc).
# If the host helper (gb-bt-bridge, systemd unit on the host) is reachable on the Waydroid bridge address, run the Java HAL that
# forwards HCI to the host's real adapter; otherwise fall back to the stock simulated controller (RootCanal) so Bluetooth keeps
# working as before. The decision is made each time the service (re)starts, i.e. at boot; restart Waydroid after installing the host
# helper. A bare port probe never touches the host adapter (the helper only takes it after a hello frame).
HOST=192.168.240.1
PORT=6611
# The vendor's audio APEX declares a Bluetooth audio HAL that it does not ship. The Bluetooth stack waits forever for a
# declared HAL, so Bluetooth would sit at TURNING_ON and never come on. Cover the declaration with an empty manifest, before
# the wait below so it is in place when the stack starts; touching apex-info-list.xml makes libvintf read the manifests
# again if it already has. Does nothing on a vendor without the file. Remove once a vendor image serves this HAL.
btaudio=/apex/com.android.hardware.audio/etc/vintf/android.hardware.bluetooth.audio.xml
if grep -q IBluetoothAudioProviderFactory $btaudio 2>/dev/null; then
    printf '<manifest version="9.0" type="device"/>\n' > /dev/gb-no-bluetooth-audio.xml
    chmod 644 /dev/gb-no-bluetooth-audio.xml
    mount -o bind /dev/gb-no-bluetooth-audio.xml $btaudio && touch /apex/apex-info-list.xml
fi
# init starts this service in the first seconds of the boot, but eth0 only gets its address once system_server is up. On a slow
# boot (the first one after an upgrade, or system_server restarting) that takes minutes, and until then the helper cannot be
# reached however long we probe: wait for the address first, and only then start the 20 s the helper gets to answer.
w=0
while [ $w -lt 600 ] && ! ip -4 addr show dev eth0 2>/dev/null | grep -q "inet "; do
    sleep 1; w=$((w + 1))
done
for i in $(seq 1 100); do                      # up to ~20 s (0.2s poll), so bthal starts as soon as the helper answers
    if toybox nc -w 1 $HOST $PORT </dev/null >/dev/null 2>&1; then
        CLASSPATH=/system/etc/bthal.apk:/system/framework/android.hidl.base-V1.0-java.jar:/system/framework/android.hidl.manager-V1.0-java.jar \
            exec app_process -Xmx24m -XX:HeapTargetUtilization=0.75 -XX:HeapMaxFree=2m -XX:HeapMinFree=512k /system/bin com.gbos.bthal.Main $HOST $PORT
    fi
    sleep 0.2
done
exec /vendor/bin/hw/android.hardware.bluetooth@1.1-service.sim
