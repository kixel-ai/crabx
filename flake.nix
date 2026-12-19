{
  description = "crabx: run a Rust CLI from its author's release, without compiling";

  # Kixel Quest's binary cache, which quest.toml opts this repository into.
  nixConfig = {
    extra-substituters = [ "https://nix.kixel.quest" ];
    extra-trusted-public-keys = [ "nix.kixel.quest-2:VxG5pPqlpBKsAoH+pudaBvTehL5DRBbkMtblKZnK8qY=" ];
  };

  inputs = {
    # quest's nixpkgs, so every repository's dev shell gets the same C compiler and mbx
    # shares build scripts, proc-macros, and the crates built on them across repositories.
    nixpkgs.follows = "quest/nixpkgs";
    quest.url = "github:kixel-ai/quest";
  };

  outputs =
    {
      self,
      nixpkgs,
      quest,
    }:
    quest.lib.mkFlake {
      inherit self nixpkgs;
      # Only rust-toolchain.toml's components, which CI and release builds also install.
      rust.extensions = [ ];
      perSystem =
        { pkgs, ... }:
        {
          shell.packages = with pkgs; [
            # The pipeline's tests classify builds through its rustc wrapper.
            cargo-auditable
            # release.py and the pipeline are Python; the npm launcher's tests run it on
            # Node and Bun, and pack its packages with npm.
            python3
            ruff
            nodejs
            bun
          ];
        };
    };
}
