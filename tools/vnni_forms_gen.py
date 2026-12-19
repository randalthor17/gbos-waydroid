#!/usr/bin/env python3
"""Generates forms.c: 264 functions, each executing one VEX AVX-VNNI instruction (all four opcodes, xmm/ymm, registers 0-15, SIB, every
displacement size, RIP-relative, aliasing) via inline asm; main() checks each against a scalar reference, catching SIGILL per case.
Used by tools/test-vnni-compat.py."""
import itertools, random
random.seed(7)
OPS = [("vpdpbusd", "busd"), ("vpdpbusds", "busds"), ("vpdpwssd", "wssd"), ("vpdpwssds", "wssds")]
REGSETS = [(0, 1, 2), (6, 9, 11), (14, 15, 8), (3, 3, 3), (12, 7, 15), (10, 2, 13)]
MEMS = [  # (name, asm operand template, setup). base=r9 (REX.B), index=r10 (REX.X)
    ("reg", None),
    ("nodisp", "(%%r9)"),
    ("disp8_aligned", "0x20(%%r9)"),         # multiple of 32 -> scales to disp8 in EVEX
    ("disp8_unaligned", "0x21(%%r9)"),       # not a multiple of 16/32 -> widened to disp32
    ("disp8_neg", "-0x40(%%r9)"),
    ("disp32", "0x1000(%%r9)"),
    ("sib", "(%%r9,%%r10,4)"),
    ("sib_disp8", "0x40(%%r9,%%r10,2)"),
    ("sib_disp32", "0x200(%%r9,%%r10,8)"),
    ("rip", "RIP"),
]
DISP = {"nodisp": 0, "disp8_aligned": 0x20, "disp8_unaligned": 0x21, "disp8_neg": -0x40, "disp32": 0x1000,
        "sib": 0, "sib_disp8": 0x40, "sib_disp32": 0x200}
SC = {"sib": 4, "sib_disp8": 2, "sib_disp32": 8}
cases = []; out = []
for (mn, tag), ymm, (d, s1, s2), (mname, tmpl) in itertools.product(OPS, (0, 1), REGSETS, MEMS):
    if mname != "reg" and (d, s1, s2) not in REGSETS[:3]: continue          # keep the matrix manageable
    r = "ymm" if ymm else "xmm"
    name = "f_%s_%s_%s_%d_%d_%d" % (tag, r, mname, d, s1, s2)
    clob = ",".join('"%s%d"' % (r if False else "ymm", x) for x in {d, s1, s2}) + ', "r9", "r10", "memory"'
    lines = []
    lines.append("static void %s(int32_t *acc, const uint8_t *a, const uint8_t *b) {" % name)
    mv = "vmovdqu"
    if mname == "rip":
        lines.append("  memcpy(g_mem, b, 32);")
        lines.append('  asm volatile("%s (%%[acc]),%%%%%s%d\\n %s (%%[a]),%%%%%s%d\\n %%{vex%%} %s %%[m],%%%%%s%d,%%%%%s%d\\n %s %%%%%s%d,(%%[acc])\\n"'
                     % (mv, r, d, mv, r, s1, mn, r, s1, r, d, mv, r, d))
        lines.append('               :: [acc]"r"(acc),[a]"r"(a),[m]"m"(g_mem) : %s);' % clob)
    else:
        if mname == "reg":
            # src2 register is loaded from b
            lines.append('  asm volatile("%s (%%[acc]),%%%%%s%d\\n %s (%%[a]),%%%%%s%d\\n %s (%%[b]),%%%%%s%d\\n %%{vex%%} %s %%%%%s%d,%%%%%s%d,%%%%%s%d\\n %s %%%%%s%d,(%%[acc])\\n"'
                         % (mv, r, d, mv, r, s1, mv, r, s2, mn, r, s2, r, s1, r, d, mv, r, d))
            lines.append('               :: [acc]"r"(acc),[a]"r"(a),[b]"r"(b) : %s);' % clob)
        else:
            disp = DISP[mname]; sc = SC.get(mname, 1)
            idx = 3 if mname in SC else 0
            lines.append('  asm volatile("mov %%[b],%%%%r9\\n sub $%d,%%%%r9\\n mov $%d,%%%%r10d\\n %s'
                         % (disp, idx, ("sub $%d,%%%%r9\\n " % (idx * sc)) if idx else ""))
            lines[-1] += ('%s (%%[acc]),%%%%%s%d\\n %s (%%[a]),%%%%%s%d\\n %%{vex%%} %s %s,%%%%%s%d,%%%%%s%d\\n %s %%%%%s%d,(%%[acc])\\n"'
                          % (mv, r, d, mv, r, s1, mn, tmpl, r, s1, r, d, mv, r, d))
            lines.append('               :: [acc]"r"(acc),[a]"r"(a),[b]"r"(b) : %s);' % clob)
    lines.append("}")
    out.append("\n".join(lines)); cases.append((name, tag, 1 if ymm else 0, mname, d, s1, s2))
c = ['#include <stdio.h>', '#include <stdint.h>', '#include <string.h>', '#include <signal.h>', '#include <setjmp.h>', '#include <dlfcn.h>',
     'static uint8_t g_mem[32] __attribute__((aligned(32)));', '']
c += out
c += ['''
static sigjmp_buf jb; static void h(int s){ siglongjmp(jb,1); }
static int32_t sat(int64_t v){ return v>2147483647LL?2147483647:(v<-2147483648LL?(-2147483647-1):(int32_t)v); }
/* tag: 0 busd 1 busds 2 wssd 3 wssds ; lanes = 4 (xmm) or 8 (ymm) ; src1 = a (as the "a" operand = vvvv), src2 = b */
static void ref(int op,int lanes,int32_t*acc,const uint8_t*a,const uint8_t*b){
  for(int i=0;i<lanes;i++){
    int64_t s=0;
    if(op<2){ for(int k=0;k<4;k++) s+=(int64_t)a[4*i+k]*(int8_t)b[4*i+k]; }   /* u8(vvvv) * s8(rm) */
    else    { for(int k=0;k<2;k++) s+=(int64_t)((int16_t)(a[4*i+2*k]|(a[4*i+2*k+1]<<8)))*(int16_t)(b[4*i+2*k]|(b[4*i+2*k+1]<<8)); }
    int64_t t=(int64_t)acc[i]+s;
    acc[i]= (op&1)? sat(t) : (int32_t)t;
  }
}
typedef void (*fn)(int32_t*,const uint8_t*,const uint8_t*);
static const struct { const char*name; fn f; int op; int ymm; } T[]={''']
for name, tag, ymm, mname, d, s1, s2 in cases:
    c.append('  {"%s", %s, %d, %d},' % (name, name, ["busd", "busds", "wssd", "wssds"].index(tag), ymm))
c.append('''};
int main(void){
  signal(SIGILL,h); signal(SIGSEGV,h);
  int n=sizeof T/sizeof T[0], pass=0, ill=0, bad=0;
  static uint8_t a[64], b[1<<13] __attribute__((aligned(64))); int32_t base[8], r[8], o[8];
  unsigned x=99;
  for(int round=0;round<4;round++){
    for(int i=0;i<64;i++){x=x*1103515245u+12345u;a[i]=x>>16;}
    for(int i=0;i<(1<<13);i++){x=x*1103515245u+12345u;b[i]=x>>16;}
    if(round==1){ for(int i=0;i<64;i++){a[i]=255;b[i]=0x80;} }            /* extremes: saturation paths */
    if(round==2){ for(int i=0;i<64;i++){a[i]=0x7f;b[i]=0x7f;} }
    for(int i=0;i<8;i++){x=x*1103515245u+12345u; base[i]= round==3?(int32_t)(0x7ffffff0u+i):(int32_t)x;}
    for(int t=0;t<n;t++){
      int lanes=T[t].ymm?8:4;
      memcpy(r,base,32); memcpy(o,base,32);
      /* the memory operand always points at b[0..31] (the harness arranges base regs so base+disp+idx*scale == b) */
      if(strstr(T[t].name,"_3_3_3")){ memcpy(r,b,32); ref(T[t].op,lanes,r,b,b); }   /* dst==src1==src2: all three hold b */
      else ref(T[t].op,lanes,r,a,b);
      if(sigsetjmp(jb,1)==0){ T[t].f(o,a,b); if(memcmp(o,r,lanes*4)==0) pass++; else {bad++; if(bad<6) printf("WRONG: %s round %d\\n",T[t].name,round);} }
      else { ill++; if(ill<3 && round==0) printf("SIGILL/SEGV: %s\\n",T[t].name); }
    }
  }
  printf("cases=%d rounds=4 -> pass=%d sigill/segv=%d wrong=%d\\n",n,pass,ill,bad);
  return 0;
}''')
open("forms.c", "w").write("\n".join(c))
print(len(cases), "forms")
