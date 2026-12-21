{
  description = "Nix packaging for the standard Sysbox compatibility runtime";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/04906337b6d53e8bb0eaf0470ae9f070a4d4eb55";
    transfer = {
      url = "github:michibiki-io/sysbox-compat/6b00ea1ff4ecc981374626f59fb40d9a28bfd5db";
      flake = false;
    };
    cilium = {
      url = "github:cilium/cilium/beb276d2f38d4aadfda14710acf8d14a0f1ba723";
      flake = false;
    };
    root = {
      url = "github:nestybox/sysbox/f1c8b73c05ef0a83e062370e0d6331560f7c529c";
      flake = false;
    };
    fs = {
      url = "github:nestybox/sysbox-fs/201ec1380ba5af0c8a677b718c7c3805af2b280c";
      flake = false;
    };
    runc = {
      url = "github:nestybox/sysbox-runc/583e8008fcf5018a40201c28505a500292fe2c83";
      flake = false;
    };
    ipc = {
      url = "github:nestybox/sysbox-ipc/2e39ef01a0aace7fb3c599c97a5f82d1e7117773";
      flake = false;
    };
    libs = {
      url = "github:nestybox/sysbox-libs/af547406cfca19a8a41f5830e06791d776f9ab7e";
      flake = false;
    };
    fuse = {
      url = "github:nestybox/fuse/5ce319439091b08f33b149cb2482039f1b0a24fe";
      flake = false;
    };
    protobufGo = {
      url = "github:protocolbuffers/protobuf-go/f9fa50e26c0ffec610c509850484a5fdecdb26ec"; # v1.36.10
      flake = false;
    };
    grpcGo = {
      url = "github:grpc/grpc-go/ec9dff77b186d5308955fe0fc50e3e4cbe187e2c"; # cmd/protoc-gen-go-grpc/v1.5.1
      flake = false;
    };
  };

  outputs =
    inputs@{ nixpkgs, ... }:
    {
      packages = nixpkgs.lib.genAttrs [ "aarch64-linux" "x86_64-linux" ] (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
          package = pkgs.callPackage ./package.nix { inherit inputs; };
        in
        {
          sysbox-compat = package;
          sysbox-proc-transfer = package;
          sysbox-cilium-lab = package;
          cilium-warning-agent = pkgs.callPackage ./cilium-warning-agent.nix { inherit inputs; };
          default = package;
        }
      );
    };
}
