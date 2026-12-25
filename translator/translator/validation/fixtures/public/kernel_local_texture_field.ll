
%Record = type { i32, ptr addrspace(1) }
define void @k(ptr addrspace(1) %dst) {
entry:
  %obj = alloca %Record, align 8
  %field = getelementptr inbounds %Record, ptr %obj, i64 0, i32 1
  store ptr addrspace(1) %dst, ptr %field, align 8
  call void @write_field(ptr %obj)
  ret void
}
define internal void @write_field(ptr %record) {
entry:
  %slot = getelementptr inbounds %Record, ptr %record, i64 0, i32 1
  %tex = load ptr addrspace(1), ptr %slot, align 8
  call void @air.write_texture_2d.i16.v4f32(ptr addrspace(1) %tex, <2 x i16> zeroinitializer, <4 x float> zeroinitializer, i16 0, i32 2)
  ret void
}
declare void @air.write_texture_2d.i16.v4f32(ptr addrspace(1), <2 x i16>, <4 x float>, i16, i32)
!air.kernel = !{!0}
!0 = !{ptr @k, !1, !2}
!1 = !{}
!2 = !{!3}
!3 = !{i32 0, !"air.texture", !"air.location_index", i32 0, i32 1, !"air.write", !"air.arg_type_name", !"texture2d<float, write>", !"air.arg_name", !"dst"}
