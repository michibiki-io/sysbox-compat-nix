{
  buildGoModule,
  common,
  inputs,
  libapparmor,
  libseccomp,
  sysboxVersion,
  variant,
}:

buildGoModule (finalAttrs: common // {
  pname = "sysbox-runc-compat";
  modRoot = "sysbox-runc";
  subPackages = [ "." ];

  proxyVendor = true;
  vendorHash = "sha256-p1O5uhycGI67bNu0ykE9zbZCPuWYBRs1E4P4ul9O6lU=";
  passthru.vendorHash = finalAttrs.vendorHash;
  buildInputs = [ libapparmor libseccomp ];
  env.CGO_ENABLED = 1;
  tags = [ "seccomp" "apparmor" "idmapped_mnt" "netgo" "osusergo" ];
  ldflags = [
    "-linkmode=external"
    "-X main.version=${sysboxVersion}-${variant}"
    "-X main.commitId=${inputs.runc.rev}+${variant}"
  ];

  doCheck = true;
  checkPhase = ''
    runHook preCheck
    go test -v -tags 'seccomp apparmor idmapped_mnt netgo osusergo' \
      ./libsysbox/syscont -run '^TestCiliumNotificationsByDefault$' -count=1
    runHook postCheck
  '';
})
