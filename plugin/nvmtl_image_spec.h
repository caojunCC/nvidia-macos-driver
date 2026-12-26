#pragma once

static inline int nvmtl_img_shape_valid(uint32_t w, uint32_t h, uint32_t type, uint32_t layers,
                                         uint32_t mips, uint32_t samples, int depth)
{
    if (!w || !h || !layers || !mips || type > 8 || layers > UINT32_MAX / mips) return 0;
    if (samples != 1 && samples != 2 && samples != 4 && samples != 8) return 0;
    if ((samples > 1) != (type == 4 || type == 8) || (samples > 1 && mips != 1)) return 0;
    if (depth && (type < 2 || type == 7)) return 0;
    if (type < 2 && h != 1) return 0;
    if ((type == 0 || type == 2 || type == 4) && layers != 1) return 0;
    if ((type == 5 || type == 6) && (w != h || layers % 6 || (type == 5 && layers != 6))) return 0;
    uint32_t extent = w > h ? w : h;
    if (type == 7 && layers > extent) extent = layers;
    return mips <= 32 && (extent >> (mips - 1)) != 0;
}

// Included after the device format probes in nvmtl_vk.c.
static inline VkImageViewType nvmtl_vk_view_type_of(const nvk_image *img)
{
    switch (img->mtl_type) {
    case 0: return VK_IMAGE_VIEW_TYPE_1D;
    case 1: return VK_IMAGE_VIEW_TYPE_1D_ARRAY;
    case 3: case 8: return VK_IMAGE_VIEW_TYPE_2D_ARRAY;
    case 5: return VK_IMAGE_VIEW_TYPE_CUBE;
    case 6: return VK_IMAGE_VIEW_TYPE_CUBE_ARRAY;
    case 7: return VK_IMAGE_VIEW_TYPE_3D;
    default: return VK_IMAGE_VIEW_TYPE_2D;
    }
}

static inline uint32_t nvmtl_img_mip_slices(const nvk_image *img, uint32_t level)
{
    uint32_t slices = img->layers;
    if (img->mtl_type == 7) slices = level < 32 ? slices >> level : 0;
    return slices ? slices : 1;
}

static inline uint32_t nvmtl_img_barrier_layer_count(const nvk_image *img, uint32_t count)
{
    return img->mtl_type == 7 ? VK_REMAINING_ARRAY_LAYERS : count;
}

static inline void nvmtl_img_populate_flags(VkImageCreateInfo *ici, nvk_image *out)
{
    const int depth = (ici->usage & VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT) != 0;
    if ((ici->usage & VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT) && nvmtl_fbfetch_on())
        ici->usage |= VK_IMAGE_USAGE_INPUT_ATTACHMENT_BIT;
    if (out->storage == 2) ici->flags |= VK_IMAGE_CREATE_EXTENDED_USAGE_BIT;
    if (!depth && (ici->tiling == VK_IMAGE_TILING_OPTIMAL || out->vfl))
        ici->flags |= VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT;
    if (ici->imageType == VK_IMAGE_TYPE_2D && ici->samples == VK_SAMPLE_COUNT_1_BIT &&
        (out->mtl_type == 5 || out->mtl_type == 6 ||
         nvmtl_vk_cube_compat(out->mtl_type, ici->extent.width, ici->extent.height, ici->arrayLayers)))
        ici->flags |= VK_IMAGE_CREATE_CUBE_COMPATIBLE_BIT;
    if (ici->imageType == VK_IMAGE_TYPE_3D && (ici->usage & VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT) &&
        nvmtl_vk_3d_slice_ok(ici->format, ici->usage))
        ici->flags |= VK_IMAGE_CREATE_2D_ARRAY_COMPATIBLE_BIT;
    ici->flags = nvmtl_sample_depth_flags(ici);
    out->vkflags = (uint32_t)ici->flags;
    out->usage = (uint32_t)ici->usage;
}

#define NVMTL_DEPTH_USAGE (VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT | VK_IMAGE_USAGE_SAMPLED_BIT | \
                           VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT)

// The placement query and the eventual allocation must describe the same image.
static inline VkImageCreateInfo nvmtl_img_optimal_info(nvk_image *out, int depth, int storage, int a8)
{
    VkImageUsageFlags usage = NVMTL_DEPTH_USAGE;
    if (depth) {
        out->bpp = out->fmt == VK_FORMAT_D16_UNORM ? 2 : out->fmt == VK_FORMAT_S8_UINT ? 1 : 4;
    } else {
        uint32_t block_bytes;
        int compressed = nvmtl_vk_format_block(out->fmt, &out->bw, &out->bh, &block_bytes);
        if (compressed) out->bpp = block_bytes;
        out->storage = storage && !a8 && !compressed && nvmtl_vk_format_is_storage(out->fmt);
        if (out->samples <= 1 && nvmtl_storage_view_needed(out->fmt, storage, out->storage, a8, compressed))
            out->storage = 2;
        usage = VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT;
        if (!compressed) usage |= VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT;
        if (out->storage) usage |= VK_IMAGE_USAGE_STORAGE_BIT;
    }
    const int volume = !depth && out->mtl_type == 7;
    VkImageCreateInfo ici = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
        .imageType = volume ? VK_IMAGE_TYPE_3D : !depth && out->mtl_type < 2 ? VK_IMAGE_TYPE_1D : VK_IMAGE_TYPE_2D,
        .format = (VkFormat)out->fmt,
        .extent = { out->w, out->h, volume ? out->layers : 1 },
        .mipLevels = out->mips,
        .arrayLayers = volume ? 1 : out->layers,
        .samples = (VkSampleCountFlagBits)(out->samples ? out->samples : 1),
        .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = usage,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED
    };
    nvmtl_img_populate_flags(&ici, out);
    return ici;
}

