fn main() {
	println!("cargo:rerun-if-changed=build.rs");
	let target = std::env::var("TARGET").expect("Cargo sets TARGET for build scripts");
	println!("cargo:rustc-env=TARGET={target}");
}
