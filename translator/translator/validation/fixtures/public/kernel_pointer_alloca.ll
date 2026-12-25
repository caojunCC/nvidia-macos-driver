
target triple = "spirv-unknown-vulkan1.2"
@next_buffer = internal addrspace(2) global i32 1

define void @k(ptr %buffers) {
entry:
  %table = load ptr, ptr %buffers, align 8
  %slot = getelementptr inbounds ptr addrspace(1), ptr %table, i64 0
  %slot_alias = bitcast ptr %slot to ptr
  %buffer = load ptr addrspace(1), ptr %slot_alias, align 8
  %cursor = alloca ptr addrspace(1), align 8
  store ptr addrspace(1) %buffer, ptr %cursor, align 8
  %current = load ptr addrspace(1), ptr %cursor, align 8
  %next = getelementptr inbounds i32, ptr addrspace(1) %current, i64 1
  store ptr addrspace(1) %next, ptr %cursor, align 8
  %destination = load ptr addrspace(1), ptr %cursor, align 8
  store i32 7, ptr addrspace(1) %destination, align 4
  ret void
}

!air.kernel = !{!0}
!0 = !{ptr @k, !1, !2}
!1 = !{}
!2 = !{!3}
!3 = !{i32 0, !"air.buffer", !"air.location_index", i32 0, ptr addrspace(2) @next_buffer, !"air.read_write", !"air.address_space", i32 1, !"air.arg_type_name", !"array_ref<void>", !"air.arg_name", !"buffers"}
