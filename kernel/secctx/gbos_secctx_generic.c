// SPDX-License-Identifier: GPL-2.0
/*
 * gbos_secctx_generic - make binder's "security context" requests work on a kernel with NO active LSM that provides
 * one (NixOS default: lockdown, capability, landlock, yama, bpf, ima).
 *
 * Android's keystore2 asks binder to attach the caller's security context to every transaction. Binder gets the
 * caller's secid (always 0 here) and calls security_secid_to_secctx(); with no LSM implementing that hook the call
 * fails with -EOPNOTSUPP, the transaction fails ("binder: ... failed to get security context") and keystore2, then
 * system_server, die. Same failure as gbos_secctx.c, but there the probed function belongs to AppArmor, which has to be
 * the ACTIVE LSM for it to ever be called. This module probes the generic entry point instead.
 *
 * A kprobe answers only the one query that can never succeed (secid 0) with a fixed string and returns to the caller.
 * Every other query runs the original untouched. The string is static, so nothing is allocated and nothing has to be
 * released (security_release_secctx() finds no LSM that owns it and does nothing).
 *
 * Do not load this on a kernel where SELinux/AppArmor/Smack is the active LSM: they have their own answer.
 */
#include <linux/module.h>
#include <linux/kprobes.h>
#include <linux/security.h>
#include <linux/lsm.h>
#include <linux/string.h>
#include <asm/linkage.h>

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Answer binder's secid-0 security-context lookups when no LSM provides one");

static char *context = "u:r:lxc-waydroid:s0";
module_param(context, charp, 0444);
MODULE_PARM_DESC(context, "security context string reported for callers");

static atomic64_t served;
static int served_get(char *buf, const struct kernel_param *kp)
{
	return scnprintf(buf, PAGE_SIZE, "%lld\n", atomic64_read(&served));
}
static const struct kernel_param_ops served_ops = { .get = served_get };
module_param_cb(served, &served_ops, NULL, 0444);

extern void gbos_secctx_g_ret(void);
asm(".pushsection .text\n"
    ".type gbos_secctx_g_ret, @function\n"
    "gbos_secctx_g_ret:\n"
    ASM_RET
    ".size gbos_secctx_g_ret, .-gbos_secctx_g_ret\n"
    ".popsection\n");

/* int security_secid_to_secctx(u32 secid, struct lsm_context *cp): rdi = secid, rsi = cp; returns the length. */
static int pre(struct kprobe *p, struct pt_regs *regs)
{
	u32 secid = (u32)regs->di;
	struct lsm_context *cp = (struct lsm_context *)regs->si;
	u32 len;

	if (secid != 0)
		return 0;
	len = strlen(context);
	if (cp) {
		cp->context = context;		/* static: never freed */
		cp->len = len;
		cp->id = LSM_ID_UNDEF;
	}
	regs->ax = len;
	atomic64_inc(&served);
	regs->ip = (unsigned long)gbos_secctx_g_ret;
	return 1;				/* registers changed: do not single-step the original instruction */
}

/* empty post_handler on purpose: it keeps the probe from being "optimized" into a jump, which would ignore the ip change */
static void post(struct kprobe *p, struct pt_regs *regs, unsigned long flags) { }

static struct kprobe kp = {
	.symbol_name = "security_secid_to_secctx",
	.pre_handler = pre,
	.post_handler = post,
};

static int __init init_fn(void)
{
	int ret;

	if (!context || !*context || strlen(context) > 200)
		return -EINVAL;
	ret = register_kprobe(&kp);
	if (ret) {
		pr_err("gbos_secctx_generic: cannot probe security_secid_to_secctx (%d)\n", ret);
		return ret;
	}
	pr_info("gbos_secctx_generic: loaded; secid-0 lookups answer \"%s\"\n", context);
	return 0;
}

static void __exit exit_fn(void)
{
	unregister_kprobe(&kp);
	pr_info("gbos_secctx_generic: unloaded (%lld lookups served)\n", atomic64_read(&served));
}

module_init(init_fn);
module_exit(exit_fn);
