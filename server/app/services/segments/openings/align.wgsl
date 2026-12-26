// Each tile compares 16 timestamps from two episodes. Compute the halo
// once so nine-frame contexts share their dot products along diagonals.
@group(0) @binding(0) var<storage, read> pairs: array<vec2<u32>>;
@group(0) @binding(1) var<storage, read> spectra: array<vec4<f32>>;
@group(0) @binding(2) var<storage, read_write> maxima: array<f32>;
var<workgroup> dots: array<f32, 576>;
var<workgroup> matches: array<f32, 256>;

@compute @workgroup_size(16, 16)
fn score(@builtin(workgroup_id) g: vec3<u32>, @builtin(local_invocation_index) lane: u32,
         @builtin(num_workgroups) groups: vec3<u32>) {
    let stride = arrayLength(&spectra) / 32u;
    let length = stride - 8u;
    let pair = pairs[g.z];
    for (var k = lane; k < 576u; k += 256u) {
        let i = g.x * 16u + k % 24u;
        let j = g.y * 16u + k / 24u;
        var accum = 0.0;
        if (i < stride && j < stride) {
            for (var b = 0u; b < 8u; b++) {
                accum += dot(spectra[(pair.x * stride + i) * 8u + b],
                             spectra[(pair.y * stride + j) * 8u + b]);
            }
        }
        dots[k] = accum;
    }
    workgroupBarrier();
    let x = lane % 16u;
    let y = lane / 16u;
    var similarity = 0.0;
    for (var k = 0u; k < 9u; k++) {
        similarity += dots[y * 24u + x + k * 25u];
    }
    let valid = g.x * 16u + x < length && g.y * 16u + y < length;
    matches[lane] = select(-2.0, similarity / 9.0, valid);
    workgroupBarrier();
    if (lane < 16u) {
        var row = -2.0;
        var col = -2.0;
        for (var k = 0u; k < 16u; k++) {
            row = max(row, matches[lane + k * 16u]);
            col = max(col, matches[lane * 16u + k]);
        }
        let n = groups.x;
        maxima[((g.z * 2u * n + g.y) * n + g.x) * 16u + lane] = row;
        maxima[(((g.z * 2u + 1u) * n + g.x) * n + g.y) * 16u + lane] = col;
    }
}
