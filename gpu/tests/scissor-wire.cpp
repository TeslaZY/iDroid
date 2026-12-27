// SPDX-License-Identifier: GPL-3.0-or-later
// Produce S11 wire data for the scissor tests. No device or guest RAM is used.
#include "RgfxEncoder.hpp"
#include "rgfx_test_ring.hpp"
#include <cassert>
#include <cstdio>

int main() {
  TestRing ring(0x8000);
  RgfxRingWriter writer(ring.base(), ring.dataSize, RGFX_CONTROL_RING_ID, TestRing::doorbell,
                        nullptr);
  for (unsigned c = 0; c < 14; ++c) {
    RgfxEncoder enc(writer, 1, 100 + c);
    RgfxRenderPassDesc pass{};
    RgfxRenderPassColorAttachment color{};
    color.texture_obj_id = 4;
    color.load_action = 1;
    color.store_action = 1;
    enc.beginRenderPass(pass, &color, 1);
    const auto begin = enc.opBytes();
    auto rect = [&](uint64_t x, uint64_t y, uint64_t w, uint64_t h) {
      enc.renderSetScissorRect(x, y, w, h);
    };
    auto draw = [&]() { enc.renderDrawPrimitives(3, 0, 3); };
    auto local = [&]() { rect(129, 65, 74, 51); };
    RgfxScissorRectElem boxes[2] = {{129, 65, 74, 51}, {200, 115, 8, 6}};
    switch (c) {
    case 0:
      local();
      draw();
      break;
    case 1:
      rect(0, 0, 3408, 2272);
      draw();
      break;
    case 2:
      draw();
      local();
      draw();
      break;
    case 3:
      rect(0, 0, 32, 32);
      draw();
      rect(3376, 2240, 32, 32);
      draw();
      break;
    case 4:
      rect(37, 17, 3360, 2250);
      draw();
      break;
    case 5:
      enc.renderSetViewport(129, 65, 74, 51, 0, 1);
      draw();
      break;
    case 6:
      enc.renderSetScissorRects(boxes, 2);
      draw();
      break;
    case 7:
      enc.renderSetScissorRects(boxes, 2);
      local();
      draw();
      break;
    case 8:
      local();
      draw();
      enc.renderSetColorStoreAction(1, 0);
      break;
    case 9:
      enc.renderSetScissorRects(boxes, 1);
      draw();
      break;
    case 10:
      local();
      draw();
      rect(257, 129, 61, 62);
      draw();
      break;
    case 11:
      rect(0, 0, 3408, 2272);
      local();
      draw();
      break;
    case 12:
      local();
      draw();
      enc.renderSetScissorRects(boxes, 2);
      break;
    case 13:
      local();
      draw();
      enc.renderExecuteCommandsInBuffer(9, 0, 1);
      break;
    }
    enc.endEncoder();
    assert(!enc.inBlock());
    auto length = enc.opBytes() - begin;
    assert(length > 0 && length < 65536);
    std::printf("%u ", c);
    for (uint64_t i = 0; i < length; i++)
      std::printf("%02x", enc.ops()[begin + i]);
    std::puts("");
  }
}
