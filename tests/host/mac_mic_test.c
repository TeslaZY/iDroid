// SPDX-License-Identifier: GPL-3.0-or-later
// On a Mac: xcrun clang tests/host/mac_mic_test.c -framework CoreAudio -framework CoreFoundation -o build/mac-mic-test
// Use pipes instead of a device or a running audio server.
#include "../../guest/audio/idroid_audio.c"
#include <assert.h>

static void devices(bool enabled) {
  AudioObjectID ids[2] = {0};
  AudioObjectPropertyAddress a = {kAudioPlugInPropertyDeviceList, kAudioObjectPropertyScopeGlobal, 0};
  UInt32 size;
  assert(property(kObjPlugIn, &a, 0, NULL, sizeof(ids), &size, ids) == kAudioHardwareNoError);
  assert(size == (enabled ? 2 : 1) * sizeof(ids[0]) && ids[0] == kObjDevice);
  if (enabled) assert(ids[1] == kObjInput);
  a.mSelector = kAudioDevicePropertyStreams;
  a.mScope = kAudioObjectPropertyScopeInput;
  OSStatus status = property(kObjInput, &a, 0, NULL, sizeof(ids), &size, ids);
  if (!enabled) {
    assert(status == kAudioHardwareBadObjectError);
    return;
  }
  assert(status == kAudioHardwareNoError && size == sizeof(ids[0]) && ids[0] == kObjMic);
  a.mScope = kAudioObjectPropertyScopeOutput;
  assert(property(kObjInput, &a, 0, NULL, sizeof(ids), &size, ids) == kAudioHardwareNoError && size == 0);
}

int main(void) {
  devices(false);
  int pcm[2], demand[2];
  assert(pipe(pcm) == 0 && pipe(demand) == 0);
  gMic = pcm[0];
  assert(fcntl(gMic, F_SETFL, O_NONBLOCK) == 0);
  devices(false);
  gDemand = demand[1];
  assert(fcntl(demand[0], F_SETFL, O_NONBLOCK) == 0);
  devices(true);

  int16_t samples[] = {-32768, 32767, -16384, 16384};
  assert(write(pcm[1], samples, sizeof(samples)) == sizeof(samples));
  Float32 out[6] = {1, 1, 1, 1, 1, 1};
  assert(DoIOOperation(NULL, kObjInput, kObjMic, 0, kAudioServerPlugInIOOperationReadInput,
                       3, NULL, out, NULL) == kAudioHardwareNoError);
  char request;
  assert(read(demand[0], &request, 1) == 1 && request == 'R');
  assert(out[0] == -1 && out[1] == 32767 / 32768.0f && out[2] == -0.5f && out[3] == 0.5f);
  assert(out[4] == 0 && out[5] == 0);
  read_mac_input(out, 3);
  for (int i = 0; i < 6; ++i) assert(out[i] == 0);
  return 0;
}
