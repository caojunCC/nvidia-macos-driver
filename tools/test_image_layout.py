#!/usr/bin/env python3
"""Run the driver's recording and queue-time layout code with a mock Vulkan queue."""
from pathlib import Path
import os
import subprocess
import tempfile

plugin = Path(__file__).resolve().parents[1] / 'plugin'
source = (plugin / 'nvmtl_vk.c').read_text()
spec = (plugin / 'nvmtl_image_spec.h').read_text()


def function(signature, text=source):
    start = text.index(signature)
    return text[start:text.index('\n}', start) + 2] + '\n'


fixture = r'''
#include <assert.h>
#include <mach/mach.h>
#include <stdatomic.h>
#include <sched.h>
#include <vulkan/vulkan.h>
#include "nvmtl_vk.h"
static VkDevice g_dev;
static int g_sample_locations;
static _Atomic uint64_t g_bars[NVMTL_BARS_N];
static _Thread_local unsigned calls, barriers;
static _Thread_local VkImageLayout last_old, last_new;
static void capture(unsigned count, const VkImageMemoryBarrier *batch)
{
    assert(count && count <= 32);
    ++calls;
    barriers += count;
    last_old = batch[count-1].oldLayout;
    last_new = batch[count-1].newLayout;
}
#define pvkCmdPipelineBarrier(cb,src,dst,flags,n,m,x,y,count,batch) capture(count,batch)
#define pvkAllocateCommandBuffers(dev,ai,out) (*(out) = (VkCommandBuffer)1, VK_SUCCESS)
#define pvkBeginCommandBuffer(...) VK_SUCCESS
#define pvkEndCommandBuffer(...) VK_SUCCESS
#define pvkCmdClearColorImage(...) ((void)0)
#define pvkCmdClearDepthStencilImage(...) ((void)0)
'''
fixture += '\n#include "nvmtl_image_layout.h"\n'
fixture += function('static inline uint32_t nvmtl_img_barrier_layer_count', spec)
fixture += function('static inline int nvmtl_img_shape_valid', spec)
fixture += function('static VkImageAspectFlags nvmtl_barrier_aspect')
fixture += function('static VkSampleLocationsInfoEXT nvmtl_sample_info')
fixture += function('static int nvmtl_img_transition_range')
fixture += function('static int nvmtl_layout_prologue_locked')
fixture += r'''
static nvk_image image = { .img = (void *)1, .mtl_type = 3, .layers = 6, .mips = 4 };
static atomic_int ready;
static void record(nvk_cmdbuf *cmd, unsigned layer, unsigned count, VkImageLayout to)
{
    assert(!nvmtl_img_transition_range(cmd, &image, 0, image.mips, layer, count, to,
                                      0, 0, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT));
}
static atomic_uint_least64_t g_seq;
static void submit(nvk_cmdbuf *cmd, int success)
{
    pthread_mutex_lock(&g_img_layout_lock);
    assert(!nvmtl_layout_prologue_locked(cmd));
    if (success) nvmtl_layout_commit_locked(&cmd->layouts, atomic_fetch_add(&g_seq, 1) + 1);
    pthread_mutex_unlock(&g_img_layout_lock);
    nvmtl_layout_discard(&cmd->layouts);
}
static void *worker(void *arg)
{
    unsigned layer = *(unsigned *)arg;
    nvk_cmdbuf cmd = {0};
    atomic_fetch_add(&ready, 1);
    while (atomic_load(&ready) != 2) sched_yield();
    for (unsigned i = 0; i < 1000; ++i) {
        record(&cmd, layer, 3, VK_IMAGE_LAYOUT_GENERAL);
        record(&cmd, layer, 3, layer ? VK_IMAGE_LAYOUT_READ_ONLY_OPTIMAL : VK_IMAGE_LAYOUT_ATTACHMENT_OPTIMAL);
        assert(!cmd.layouts.heap && cmd.layouts.count == 12);
        if (i % 3 == 1) nvmtl_layout_discard(&cmd.layouts);
        else submit(&cmd, i % 3 == 0);
        (void)nvmtl_img_get_layout(&image, 3, 5 - layer);
    }
    return NULL;
}
int main(void)
{
    for (int depth = 0; depth < 2; ++depth) {
        assert(!nvmtl_img_shape_valid(32,16,5,6,1,1,depth));
        assert(!nvmtl_img_shape_valid(32,32,8,6,2,4,depth));
        assert(!nvmtl_img_shape_valid(32,32,8,6,1,3,depth));
        assert(nvmtl_img_shape_valid(32,32,8,6,1,4,depth));
    }
    nvk_image volume = { .mtl_type = 7, .layers = 32, .mips = 4 };
    assert(!nvmtl_img_set_layout_range(&volume, 1, 1, 5, 1, VK_IMAGE_LAYOUT_READ_ONLY_OPTIMAL));
    assert(!volume.sub_layouts_heap && volume.layout_mixed);
    assert(nvmtl_img_get_layout(&volume, 1, 0) == VK_IMAGE_LAYOUT_READ_ONLY_OPTIMAL);
    assert(nvmtl_img_get_layout(&volume, 0, 5) == VK_IMAGE_LAYOUT_UNDEFINED);
    nvmtl_img_reset_layout(&volume, VK_IMAGE_LAYOUT_GENERAL);
    assert(!volume.layout_mixed && volume.layout == VK_IMAGE_LAYOUT_GENERAL);
    pthread_t threads[2];
    unsigned layers[] = {0,3};
    for (int i = 0; i < 2; ++i) assert(!pthread_create(&threads[i], NULL, worker, &layers[i]));
    for (int i = 0; i < 2; ++i) assert(!pthread_join(threads[i], NULL));
    for (unsigned m = 0; m < 4; ++m)
        for (unsigned l = 0; l < 6; ++l)
            assert(nvmtl_img_get_layout(&image,m,l) ==
                   (l < 3 ? VK_IMAGE_LAYOUT_ATTACHMENT_OPTIMAL : VK_IMAGE_LAYOUT_READ_ONLY_OPTIMAL));
    assert(image.layout_mixed && image.sub_layouts_cap == 24);
    nvk_cmdbuf first = {0}, second = {0};
    record(&first, 0, 6, VK_IMAGE_LAYOUT_GENERAL);
    record(&second, 0, 3, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);
    submit(&second, 1);
    barriers = 0;
    submit(&first, 1);
    assert(barriers == 4 && last_old == VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL &&
           last_new == VK_IMAGE_LAYOUT_ATTACHMENT_OPTIMAL);
    assert(!image.layout_mixed && image.layout == VK_IMAGE_LAYOUT_GENERAL);
    record(&first, 0, 1, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL);
    submit(&first, 0);
    assert(nvmtl_img_get_layout(&image,0,0) == VK_IMAGE_LAYOUT_GENERAL);
    nvmtl_img_release_layouts(&image);
    assert(!image.sub_layouts_heap && !image.layout_id);

    image.layers = 64;
    image.mips = 1;
    for (unsigned i = 0; i < 64; ++i)
        record(&first, i, 1, i % 2 ? VK_IMAGE_LAYOUT_GENERAL : VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);
    assert(first.layouts.heap);
    calls = barriers = 0;
    record(&first, 0, 64, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL);
    assert(calls == 2 && barriers == 64);
    nvmtl_layout_discard(&first.layouts);
    assert(!image.layout && !image.sub_layouts_heap);
    record(&second, 0, 64, VK_IMAGE_LAYOUT_GENERAL);
    nvmtl_img_release_layouts(&image);
    pthread_mutex_lock(&g_img_layout_lock);
    assert(nvmtl_layout_prologue_locked(&second) == -1);
    pthread_mutex_unlock(&g_img_layout_lock);
    nvmtl_layout_discard(&second.layouts);
}
'''
with tempfile.TemporaryDirectory() as temp:
    path = Path(temp)
    (path / 'layout.c').write_text(fixture)
    candidates = [
        Path(os.environ['VULKAN_SDK']) / 'include' if os.environ.get('VULKAN_SDK') else None,
        Path.home() / 'VulkanSDK/1.4.363.1/macOS/include',
        Path.home() / 'Vulkan-Headers/include',
    ]
    include = next((p for p in candidates if p and (p / 'vulkan/vulkan.h').exists()), Path.home() / 'Vulkan-Headers/include')
    for sanitizer in ('address,undefined', 'thread'):
        subprocess.run(['xcrun', 'clang', '-O1', '-g', '-fsanitize=' + sanitizer,
                        '-fno-sanitize-recover=all', '-I' + str(plugin), '-I' + str(include),
                        str(path / 'layout.c'), '-o', str(path / 'test')], check=True)
        subprocess.run([str(path / 'test')], check=True)
        print('PASS', sanitizer)
