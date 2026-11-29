// Rules out musl and Windows, which the pipeline's fixture run must skip while it still builds
// the glibc Linux target: cargo-zigbuild and cargo each report this `compile_error!`.
#[cfg(any(windows, target_env = "musl"))]
compile_error!("crabx-pipeline-fixture-skip does not support musl or Windows");

fn main() {
    println!("crabx skip fixture");
}
