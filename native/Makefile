# Native pieces of GBOS. Two toolchains:
#   * Android NDK clang  -> runs inside the container (bionic):  input-bridge, vpd-stub, the shims, the ARM vdso
#   * host gcc, static   -> runs inside the container (no libc dependency): unlock-signin, eval-js
# Prebuilt copies are published as release assets, so most users never need to run this.
#
#   make NDK=$HOME/android-ndk-r27c
NDK     ?= $(HOME)/android-ndk-r27c
TOOLBIN := $(NDK)/toolchains/llvm/prebuilt/linux-x86_64/bin
CC_AND  := $(TOOLBIN)/x86_64-linux-android34-clang
OUT     ?= out

HOST_BINS := $(OUT)/unlock-signin $(OUT)/eval-js $(OUT)/gb-dhcpd $(OUT)/gb-portrelay $(OUT)/gb-zygote-stub
NDK_BINS  := $(OUT)/input-bridge $(OUT)/vpd-stub $(OUT)/libgb-sf-waydroid.so $(OUT)/libgb-hwc-waydroid.so $(OUT)/libnative_bridge_vdso.so

all: $(NDK_BINS) $(HOST_BINS)
host: $(HOST_BINS)   # no NDK needed

$(OUT):
	mkdir -p $(OUT)

# The 2026-11-04 rebuild of the original source (PTR_H=1080) was instruction-for-instruction identical to the working binary.
# It has since learned to follow the live display size (waydroid.display_width/height); that build has not been run on a device yet.
$(OUT)/input-bridge: input-bridge.c | $(OUT)
	$(CC_AND) -O2 -o $@ $< -llog

# libbinder_ndk's AServiceManager_* are platform-only, so they are resolved at runtime in the container.
# Verified: byte-identical to the binary the working image uses.
$(OUT)/vpd-stub: vpd-stub.c | $(OUT)
	$(CC_AND) -O2 -Wl,--unresolved-symbols=ignore-all -o $@ $< -lbinder_ndk

$(OUT)/libgb-sf-waydroid.so: sf-waydroid-shim.c | $(OUT)
	$(CC_AND) -shared -fPIC -O2 -Wall -Wextra -Wl,-soname,libgb-sf-waydroid.so -o $@ $< -ldl -llog

$(OUT)/libgb-hwc-waydroid.so: hwc-waydroid-shim.c | $(OUT)
	$(CC_AND) -shared -fPIC -O2 -Wall -Wextra -Wl,-soname,libgb-hwc-waydroid.so -o $@ $< -ldl -llog

# ARM64, not x86: the ARM side of Google's translator. Linked like AOSP's own Android.bp does it (vdso/Android.bp).
$(OUT)/libnative_bridge_vdso.so: vdso-arm64.S | $(OUT)
	$(TOOLBIN)/clang --target=aarch64-linux-android35 -shared -nostdlib -Wl,--exclude-libs,ALL -Wl,-soname,linux-vdso.so.1 \
		-Wl,-z,separate-code -Wl,--image-base=0x4000 -Wl,--hash-style=both -Wl,-z,max-page-size=16384 -o $@ $<

$(OUT)/unlock-signin: unlock-signin.c | $(OUT)
	gcc -O2 -static -o $@ $<

$(OUT)/eval-js: eval-js.c | $(OUT)
	gcc -O2 -static -o $@ $<

# Small static helpers whose sources live with the recipe scripts that install them.
$(OUT)/gb-dhcpd: ../recipe/fakeap/gb-dhcpd.c | $(OUT)
	gcc -O2 -static -o $@ $<

$(OUT)/gb-portrelay: ../recipe/portrelay/gb-portrelay.c | $(OUT)
	gcc -O2 -static -o $@ $<

$(OUT)/gb-zygote-stub: gb-zygote-stub.c | $(OUT)
	gcc -O2 -static -o $@ $<

# Optional hybrid-GPU module (gpu/): the Vulkan routing shim that is mounted into the container as vulkan.virtio.so.
# Built here with the NDK; same exported symbols, dependencies and soname as the binary the module was tested with
# (that one was linked with host gcc and is offered as a release asset). Not part of `all`.
$(OUT)/vulkan.hybrid64.so: ../gpu/vulkan_hybrid.c | $(OUT)
	$(CC_AND) -shared -fPIC -O2 -Wl,-soname,libvulkan_virtio.so -o $@ $< -ldl -llog
gpu-shim: $(OUT)/vulkan.hybrid64.so

clean:
	rm -rf $(OUT)
.PHONY: all host gpu-shim clean
