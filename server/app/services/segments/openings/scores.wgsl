// One workgroup per observation. Parameter layout follows the two .npz models.
@group(0) @binding(0) var<storage, read> params: array<f32>;
@group(0) @binding(1) var<storage, read> inputs: array<f32>;
@group(0) @binding(2) var<storage, read_write> scores: array<f32>;
var<workgroup> partial: array<f32, 32>;

@compute @workgroup_size(32)
fn score(@builtin(workgroup_id) group: vec3<u32>, @builtin(local_invocation_index) lane: u32) {
    var accum = params[1088u + lane];
    for (var k = 0u; k < 32u; k++) {
        let value = (inputs[group.x * 32u + k] - params[k]) / params[32u + k];
        accum += value * params[64u + 32u * k + lane];
    }
    partial[lane] = tanh(accum) * params[1120u + lane];
    workgroupBarrier();
    if (lane == 0u) {
        var logit = params[1152u];
        for (var k = 0u; k < 32u; k++) {
            logit += partial[k];
        }
        scores[group.x] = 1.0 / (1.0 + exp(-clamp(logit, -60.0, 60.0)));
    }
}
