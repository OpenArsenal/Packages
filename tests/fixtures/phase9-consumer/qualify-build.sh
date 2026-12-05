#!/usr/bin/env bash
# Run only as root inside the dedicated disposable Arch systemd guest.
set -euo pipefail
test "$(id -u)" = 0
test "$(systemd-detect-virt --container)" = docker
test -f /work/.phase9-disposable
pin="${1:?supply the exact signed toolkit commit}"
test "$(runuser -u toolkit -- git -C /work/toolkit rev-parse HEAD)" = "$pin"
test ! -e /work/consumer
cd /work/toolkit
printf 'Toolkit pin: %s\n' "$pin"
systemctl set-property --runtime init.scope TasksMax=1024
pacman-key --init
pacman-key --populate archlinux

consumer=/work/consumer
resources="$consumer/resources"
archives="$resources/archives"
database="$consumer/host-db"
install -d -o toolkit -g toolkit "$consumer" "$resources" "$archives" \
  "$consumer/recipes/phase9-dependency" "$consumer/recipes/phase9-consumer"
cp -a /var/lib/pacman "$database"
pacman-conf > "$consumer/bootstrap.conf"
sed -E "s|^DBPath = .*|DBPath = $database/|; s|^LogFile = .*|LogFile = $consumer/pacman.log|" \
  "$consumer/bootstrap.conf" > "$consumer/pacman.conf"
cat >> "$consumer/pacman.conf" <<PACMAN

[satellite]
SigLevel = Never
Server = file://$archives
PACMAN
# Only the disposable guest's default config is redirected. The bootstrap
# config does not include the fixture repository or use its DBPath.
cp -a /etc/pacman.conf /work/original-pacman.conf
ln -sfn "$consumer/pacman.conf" /etc/pacman.conf
test "$(pacman-conf DBPath)" = "$database"
pacman-conf --repo satellite Server
bsdtar -czf "$database/sync/satellite.db" -T /dev/null
printf 'do not invalidate\n' > "$database/sync/unrelated.files.sig"
find /var/lib/pacman/sync -type f -print0 | sort -z | xargs -0 sha256sum > /work/default-sync.sha256

sed \
  -e 's@{{ config_root }}/recipe sources@{{ config_root }}/recipes@' \
  -e 's@Required TrustedOnly@Never@' \
  -e 's@{{ env.REPO_BASE }}/chroots@{{ config_root }}/chroots@' \
  "$PWD/tests/fixtures/phase9-consumer/mise.toml" > "$consumer/mise.toml"
printf 'CHROOT_PACMAN_CONF = "{{ config_root }}/bootstrap.conf"\n' >> "$consumer/mise.toml"
printf 'phase9-consumer\n' > "$consumer/requested.txt"
cat > "$consumer/recipes/phase9-dependency/PKGBUILD" <<'PKGBUILD'
pkgname=phase9-dependency
pkgver=1
pkgrel=1
pkgdesc='Disposable Phase 9 dependency'
arch=(any)
license=(0BSD)
package() {
  install -d "$pkgdir/usr/share/phase9"
  printf 'built and published\n' > "$pkgdir/usr/share/phase9/dependency"
}
PKGBUILD
cat > "$consumer/recipes/phase9-consumer/PKGBUILD" <<'PKGBUILD'
pkgname=phase9-consumer
pkgver=1
pkgrel=1
pkgdesc='Disposable Phase 9 consumer'
arch=(any)
license=(0BSD)
depends=('phase9-dependency=1-1')
package() {
  install -Dm644 /usr/share/phase9/dependency "$pkgdir/usr/share/phase9/consumer"
}
PKGBUILD
printf 'toolkit ALL=(ALL:ALL) NOPASSWD: ALL\n' > /etc/sudoers.d/phase9-fixture
chmod 0440 /etc/sudoers.d/phase9-fixture
chown -R toolkit:toolkit "$consumer/recipes"
cd "$consumer"
for recipe in recipes/*; do
  (cd "$recipe"; runuser -u toolkit -- makepkg --printsrcinfo > .SRCINFO)
done
runuser -u toolkit -- git init -q
runuser -u toolkit -- git add mise.toml requested.txt bootstrap.conf pacman.conf recipes
export MISE_TRUSTED_CONFIG_PATHS=/work
export MISE_OFFLINE=true
runuser -u toolkit -- mise tasks validate
runuser -u toolkit -- mise run --skip-tools pkg:plan | tee /work/plan.tsv
printf 'phase9-dependency\t%s/recipes/phase9-dependency\nphase9-consumer\t%s/recipes/phase9-consumer\n' \
  "$consumer" "$consumer" | cmp - /work/plan.tsv
(
  cd recipes/phase9-consumer
  runuser -u toolkit -- mise run --skip-tools pkg:build
)
test -z "$(runuser -u toolkit -- mise run --skip-tools pkg:plan)"
cmp "$archives/satellite.db.tar.gz" "$database/sync/satellite.db"
test "$(cat "$database/sync/unrelated.files.sig")" = 'do not invalidate'
sha256sum --check --status /work/default-sync.sha256
test "$(grep -Fc '[PACMAN] Running '\''pacman -Sy --noconfirm'\''' "$consumer/pacman.log")" = 1
pacman -Sl satellite
for name in phase9-dependency phase9-consumer; do
  basename="$name-1-1-any.pkg.tar.zst"
  test "$(bsdtar -xOf "$archives/satellite.db.tar.gz" "$name-1-1/desc" | grep -A1 '^%FILENAME%$' | tail -1)" = "$basename"
  test "$(pacman -Qp -- "$archives/$basename")" = "$name 1-1"
  sha256sum "$archives/$basename"
done
bsdtar -xOf "$archives/phase9-consumer-1-1-any.pkg.tar.zst" usr/share/phase9/consumer
cat "$consumer/pacman.log"
printf 'PASS: both packages indexed and the consumer-only host database refreshed\n'
