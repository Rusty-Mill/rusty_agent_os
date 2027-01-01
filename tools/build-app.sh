#!/bin/sh
set -eu
out=${1:?usage: sh tools/build-app.sh OUTPUT.elf [primary|collective-drop|collective|member|member-drop|receipt-early|receipt|receipt-cut|issuer|executor|peer|quota|resident|adapter|companion|mail|client|server|provider|consumer|logger|settings|agent|objects|probe|files|fileprobe|restoreprobe|workspace|journal|journal2|dispatch|sum|primes|dispatch-cut|sum-fault|sum-bad]}
src=userspace/app.rs
case ${2-primary} in
    primary) set -- ;;
    issuer|executor) src=userspace/federation.rs; set -- --cfg "$2" ;;
    collective-drop) src=userspace/collective.rs; set -- --cfg drop_reply ;;
    collective) src=userspace/collective.rs; set -- ;;
    member-drop) src=userspace/scoped.rs; set -- --cfg member --cfg drop_reply ;;
    member) src=userspace/scoped.rs; set -- --cfg member ;;
    peer) src=userspace/scoped.rs; set -- --cfg peer ;;
    quota|resident|adapter) src=userspace/scoped.rs; set -- --cfg "$2" ;;
    restoreprobe) src=userspace/restoreprobe.rs; set -- ;;
    companion) set -- --cfg companion ;;
    sum-bad) src=userspace/agents.rs; set -- --cfg sum --cfg worker_bad -C opt-level=z -C lto=fat -C codegen-units=1 ;;
    sum-fault) src=userspace/agents.rs; set -- --cfg sum --cfg worker_fault -C opt-level=z -C lto=fat -C codegen-units=1 ;;
    receipt-early) src=userspace/agents.rs; set -- --cfg receipt --cfg receipt_early -C opt-level=z -C lto=fat -C codegen-units=1 ;;
    receipt-cut) src=userspace/agents.rs; set -- --cfg receipt --cfg cut -C opt-level=z -C lto=fat -C codegen-units=1 ;;
    dispatch-cut) src=userspace/agents.rs; set -- --cfg dispatch --cfg cut -C opt-level=z -C lto=fat -C codegen-units=1 ;;
    dispatch|sum|primes|receipt) src=userspace/agents.rs; set -- --cfg "$2" -C opt-level=z -C lto=fat -C codegen-units=1 ;;
    journal2) src=userspace/journal.rs; set -- --cfg journal2 ;;
    journal) src=userspace/journal.rs; set -- ;;
    workspace) src=userspace/files.rs; set -- --cfg files --cfg workspace -C opt-level=z -C lto=fat -C codegen-units=1 ;;
    files|fileprobe) src=userspace/files.rs; set -- --cfg "$2" -C lto=fat -C codegen-units=1 ;;
    objects|probe) src=userspace/objects.rs; set -- --cfg "$2" -C opt-level=z -C lto=fat -C codegen-units=1 ;;
    logger|settings|agent) src=userspace/system.rs; set -- --cfg "$2" ;;
    provider|consumer) src=userspace/node.rs; set -- --cfg "$2" ;;
    mail|client|server) src=userspace/$2.rs; set -- ;;
    *) echo 'unknown app variant' >&2; exit 2 ;;
esac
rustc "$@" --edition=2021 --target x86_64-unknown-none -C opt-level=s \
    -C panic=abort -C relocation-model=static -C strip=symbols \
    -C link-arg=-Tuserspace/app.ld -C link-arg=-z -C link-arg=max-page-size=4096 \
    "$src" -o "$out"
