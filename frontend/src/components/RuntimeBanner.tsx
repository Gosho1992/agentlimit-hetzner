import type { Defaults } from "../types";

export default function RuntimeBanner({ defaults }: { defaults: Defaults | null }) {
  const label = defaults?.runtime_label ?? "Hardened Docker (shared-kernel)";
  return (
    <div className="banner">
      <span className="banner-runtime">{label}</span>
      <span className="banner-note">
        Shared-kernel containers with seccomp, AppArmor (Linux), dropped capabilities and
        network isolation. This is <strong>not</strong> microVM isolation; a host-kernel
        compromise can escape. Evidence exports carry{" "}
        <code>{defaults?.runtime_class ?? "hardened_docker_shared_kernel"}</code>.
      </span>
      {defaults && (
        <span className="banner-profile">profile: {defaults.deployment_profile}</span>
      )}
    </div>
  );
}
