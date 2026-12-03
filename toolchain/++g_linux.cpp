// ++g.cpp —— ++C 语言编译器，C 后端版（完整扩展）
// Linux 编译: g++ -std=c++14 -O2 -o ++g ++g_linux.cpp
// 使用: ./++g source.cqq -o output

#include <bits/stdc++.h>
using namespace std;

// 预处理器宏定义（支持对象式与函数式）
struct MacroDef {
    string name;
    vector<string> params; // 为空表示对象式宏
    string body;           // 替换文本
};

// === Linux 移植版：用 ANSI 转义序列替代 Windows 控制台 API ===
// 原版第 15~64 行的 __declspec(dllimport) / GetStdHandle / SetConsoleTextAttribute
// 仅用于终端着色，这里等价改写；第 65 行起的翻译逻辑完全保持原样。
#include <unistd.h>

static bool g_colorEnabled = false;

void initColor() {
    const char* no = getenv("NO_COLOR");
    g_colorEnabled = (!no || !*no) && isatty(STDERR_FILENO);
}
void setColorRed()    { if (g_colorEnabled) cerr << "\033[1;31m"; }
void setColorYellow() { if (g_colorEnabled) cerr << "\033[1;33m"; }
void resetColor()     { if (g_colorEnabled) cerr << "\033[0m"; }


// 立即打印红色错误
void printError(const string& msg) {
    setColorRed();
    cerr << msg << endl;
    resetColor();
}

// 立即打印黄色警告
void printWarning(const string& msg) {
    setColorYellow();
    cerr << msg << endl;
    resetColor();
}

// ============================================================
//  1. 类型
// ============================================================
enum class BT { VOID, BOOL, CHAR, INT, LL, DOUBLE, PAIR, TUPLE, STRUCT };

struct Type {
    BT b = BT::INT;
    int ptr = 0;
    bool isUnsigned = false;
    bool isConst = false;
    vector<Type> args;
    string structName = ""; // 如果是 STRUCT，记录类名

    bool operator==(const Type& o) const {
        if (b != o.b || ptr != o.ptr || isUnsigned != o.isUnsigned || isConst != o.isConst || structName != o.structName) 
            return false;
        if (args.size() != o.args.size()) return false;
        for (size_t i = 0; i < args.size(); i++)
            if (!(args[i] == o.args[i])) return false;
        return true;
    }
    bool operator!=(const Type& o) const { return !(*this == o); }

    bool isDouble() const { return b == BT::DOUBLE && ptr == 0; }
    bool isVoid()   const { return b == BT::VOID && ptr == 0; }
    bool isPair()   const { return b == BT::PAIR && ptr == 0; }
    bool isTuple()  const { return b == BT::TUPLE && ptr == 0; }
    bool isStruct() const { return b == BT::STRUCT && ptr == 0; }

    bool isIntLike() const {
        return ptr == 0 && (b == BT::INT || b == BT::LL || b == BT::BOOL);
    }
};

// ============================================================
//  2. 词法分析
// ============================================================
enum class TK {
    END, ID, INT_LIT, DBL_LIT, STR_LIT,
    K_INT, K_BOOL, K_CHAR, K_DOUBLE, K_LONG, K_VOID, K_UNSIGNED, K_CONST, K_INLINE,
    K_IF, K_ELSE, K_FOR, K_WHILE, K_DO, K_RETURN, K_BREAK, K_CONTINUE,
    K_TRUE, K_FALSE,
    LP, RP, LB, RB, LSB, RSB,
    SEMI, COMMA,
    PLUS, MINUS, STAR, SLASH, PERCENT, POW,
    TILDE, NOT, AMP, PIPE, CARET,
    ANDAND, OROR,
    LT, GT, LE, GE, EQ, SEQ, NE, SNE, ASSIGN,
    PLUSEQ, MINUSEQ, STAREQ, SLASHEQ, PERCENTEQ, AMPEQ, PIPEEQ, CARETEQ,
    SHL, SHR, SHLEQ, SHREQ,
    INC, DEC, COLON, QUESTION, ARROW, SHARP, DOT,
    COLONCOLON,
    K_STRUCT, K_CLASS
};

struct Token {
    TK k = TK::END;
    string s;
    long long i = 0;
    unsigned long long ui = 0;
    bool isUnsigned = false;
    double d = 0;
    int line = 1;
};

static string tkDesc(const Token& t) {
    switch (t.k) {
        case TK::END: return "文件结束";
        case TK::ID:  return "标识符 '" + t.s + "'";
        case TK::INT_LIT: return "整数 " + to_string(t.i);
        case TK::DBL_LIT: return "浮点数";
        case TK::STR_LIT: return "字符串";
        case TK::COLONCOLON: return "'::'";
        default: return t.s.empty() ? "记号" : "'" + t.s + "'";
    }
}

struct Lexer {
    const string& src;
    size_t p = 0;
    int line = 1;
    vector<Token> out;
    string err;

    Lexer(const string& s) : src(s) {}
    char cur() const { return p < src.size() ? src[p] : '\0'; }
    char at(size_t k) const { return p + k < src.size() ? src[p + k] : '\0'; }
    void adv() { if (p < src.size()) { if (src[p] == '\n') line++; p++; } }
    void push(TK k, const string& s = "") {
        Token t; t.k = k; t.s = s; t.line = line; out.push_back(t);
    }
    bool matchOp(const char* op, TK k) {
        size_t n = strlen(op);
        if (src.compare(p, n, op) == 0) {
            push(k, op);
            for (size_t i = 0; i < n; i++) adv();
            return true;
        }
        return false;
    }

    void lex() {
        static const map<string, TK> kws = {
            {"int", TK::K_INT}, {"bool", TK::K_BOOL}, {"char", TK::K_CHAR},
			{"double", TK::K_DOUBLE}, {"long", TK::K_LONG}, {"void", TK::K_VOID},
			{"unsigned", TK::K_UNSIGNED}, {"const", TK::K_CONST}, {"inline", TK::K_INLINE},
            {"if", TK::K_IF}, {"else", TK::K_ELSE}, {"for", TK::K_FOR},
            {"while", TK::K_WHILE}, {"do", TK::K_DO}, {"return", TK::K_RETURN},
            {"break", TK::K_BREAK}, {"continue", TK::K_CONTINUE},
            {"true", TK::K_TRUE}, {"false", TK::K_FALSE},
            {"struct", TK::K_STRUCT}, {"class", TK::K_CLASS}
        };
        while (p < src.size()) {
            char c = cur();
            if (isspace((unsigned char)c)) { adv(); continue; }
            if (c == '/' && at(1) == '/') { while (p < src.size() && cur() != '\n') adv(); continue; }
            if (c == '/' && at(1) == '*') {
                adv(); adv();
                while (p < src.size() && !(cur() == '*' && at(1) == '/')) adv();
                if (p < src.size()) { adv(); adv(); }
                continue;
            }
            if (isalpha((unsigned char)c) || c == '_') {
                string s;
                while (p < src.size() && (isalnum((unsigned char)cur()) || cur() == '_')) { s += cur(); adv(); }
                auto it = kws.find(s);
                if (it != kws.end()) push(it->second, s);
                else push(TK::ID, s);
                continue;
            }
            if (isdigit((unsigned char)c) || (c == '.' && isdigit((unsigned char)at(1)))) {
                string num; bool isF = false;
                if (c == '0' && (at(1) == 'x' || at(1) == 'X')) {
                    adv(); adv();
                    while (isxdigit((unsigned char)cur())) { num += cur(); adv(); }
                    Token t; t.k = TK::INT_LIT; t.line = line;
                    t.i = strtoll(num.c_str(), nullptr, 16);
                    out.push_back(t);
                    while (cur()=='u'||cur()=='U'||cur()=='l'||cur()=='L') adv();
                    continue;
                }
                while (isdigit((unsigned char)cur())) { num += cur(); adv(); }
                if (cur() == '.') { isF = true; num += cur(); adv(); while (isdigit((unsigned char)cur())) { num += cur(); adv(); } }
                if (cur() == 'e' || cur() == 'E') {
                    isF = true; num += cur(); adv();
                    if (cur() == '+' || cur() == '-') { num += cur(); adv(); }
                    while (isdigit((unsigned char)cur())) { num += cur(); adv(); }
                }
                bool hasU = false;
                while (cur()=='u'||cur()=='U'||cur()=='l'||cur()=='L'||cur()=='f'||cur()=='F') {
                    if (cur()=='f'||cur()=='F') isF = true;
                    if (cur()=='u'||cur()=='U') hasU = true;
                    adv();
                }
                Token t; t.line = line;
                if (isF) { t.k = TK::DBL_LIT; t.d = strtod(num.c_str(), nullptr); }
                else { 
                    t.k = TK::INT_LIT; 
                    t.ui = strtoull(num.c_str(), nullptr, 10);
                    t.isUnsigned = hasU || (t.ui > 9223372036854775807ULL);
                    t.i = (long long)t.ui;
                }
                out.push_back(t);
                continue;
            }
            if (c == '"') {
                adv(); string s;
                while (p < src.size() && cur() != '"') {
                    if (cur() == '\\') {
                        adv(); char e = cur();
                        switch (e) {
                            case 'n': s += '\n'; break; case 't': s += '\t'; break;
                            case 'r': s += '\r'; break; case '\\': s += '\\'; break;
                            case '"': s += '"'; break;  case '0': s += '\0'; break;
                            default: s += e;
                        }
                        adv();
                    } else { s += cur(); adv(); }
                }
                adv();
                Token t; t.k = TK::STR_LIT; t.s = s; t.line = line;
                out.push_back(t);
                continue;
            }
            if (c == '\'') {
                adv(); char v = 0;
                if (cur() == '\\') {
                    adv(); char e = cur();
                    switch (e) { case 'n': v='\n'; break; case 't': v='\t'; break;
                                 case '0': v='\0'; break; case '\\': v='\\'; break;
                                 case '\'': v='\''; break; default: v=e; }
                    adv();
                } else { v = cur(); adv(); }
                if (cur() == '\'') adv();
                Token t; t.k = TK::INT_LIT; t.i = (long long)(signed char)v; t.line = line;
                out.push_back(t);
                continue;
            }
            if (matchOp("===", TK::SEQ)) continue;
            if (matchOp("!==", TK::SNE)) continue;
            if (matchOp("^^", TK::POW)) continue;
            if (matchOp("<<=", TK::SHLEQ)) continue;
            if (matchOp(">>=", TK::SHREQ)) continue;
            if (matchOp("<<", TK::SHL)) continue;
            if (matchOp(">>", TK::SHR)) continue;
            if (matchOp("<=", TK::LE)) continue;
            if (matchOp(">=", TK::GE)) continue;
            if (matchOp("==", TK::EQ)) continue;
            if (matchOp("!=", TK::NE)) continue;
            if (matchOp("&&", TK::ANDAND)) continue;
            if (matchOp("||", TK::OROR)) continue;
            if (matchOp("++", TK::INC)) continue;
            if (matchOp("--", TK::DEC)) continue;
            if (matchOp("+=", TK::PLUSEQ)) continue;
            if (matchOp("-=", TK::MINUSEQ)) continue;
            if (matchOp("*=", TK::STAREQ)) continue;
            if (matchOp("/=", TK::SLASHEQ)) continue;
            if (matchOp("%=", TK::PERCENTEQ)) continue;
            if (matchOp("&=", TK::AMPEQ)) continue;
            if (matchOp("|=", TK::PIPEEQ)) continue;
            if (matchOp("^=", TK::CARETEQ)) continue;
            if (matchOp("->", TK::ARROW)) continue;
            if (matchOp("::", TK::COLONCOLON)) continue;
            switch (c) {
                case '(': push(TK::LP, "("); adv(); break;
                case ')': push(TK::RP, ")"); adv(); break;
                case '{': push(TK::LB, "{"); adv(); break;
                case '}': push(TK::RB, "}"); adv(); break;
                case '[': push(TK::LSB, "["); adv(); break;
                case ']': push(TK::RSB, "]"); adv(); break;
                case ';': push(TK::SEMI, ";"); adv(); break;
                case ',': push(TK::COMMA, ","); adv(); break;
                case '+': push(TK::PLUS, "+"); adv(); break;
                case '-': push(TK::MINUS, "-"); adv(); break;
                case '*': push(TK::STAR, "*"); adv(); break;
                case '/': push(TK::SLASH, "/"); adv(); break;
                case '%': push(TK::PERCENT, "%"); adv(); break;
                case '~': push(TK::TILDE, "~"); adv(); break;
                case '!': push(TK::NOT, "!"); adv(); break;
                case '&': push(TK::AMP, "&"); adv(); break;
                case '|': push(TK::PIPE, "|"); adv(); break;
                case '^': push(TK::CARET, "^"); adv(); break;
                case '<': push(TK::LT, "<"); adv(); break;
                case '>': push(TK::GT, ">"); adv(); break;
                case '=': push(TK::ASSIGN, "="); adv(); break;
                case ':': push(TK::COLON, ":"); adv(); break;
                case '?': push(TK::QUESTION, "?"); adv(); break;
                case '#': push(TK::SHARP, "#"); adv(); break;
                case '.': push(TK::DOT, "."); adv(); break;
                default:
                    err = string("无法识别的字符 '") + c + "'";
                    return;
            }
        }
        Token t; t.k = TK::END; t.line = line;
        out.push_back(t);
    }
};

// ============================================================
//  3. AST
// ============================================================
struct Var;
struct Expr { Type ty; int line = 0; virtual ~Expr() {} };
using EP = unique_ptr<Expr>;

struct EIntLit : Expr { 
    long long v; 
    unsigned long long uv = 0;
    bool isUnsigned = false;
    EIntLit(long long x):v(x){ ty.b = (x > INT_MAX || x < INT_MIN) ? BT::LL : BT::INT; }
};
struct EDblLit : Expr { double v; EDblLit(double x):v(x){ ty.b = BT::DOUBLE; } };
struct EBoolLit: Expr { bool v; EBoolLit(bool x):v(x){ ty.b = BT::BOOL; } };
struct EStrLit : Expr { string s; EStrLit(const string& s):s(s){ ty.b = BT::CHAR; ty.ptr = 1; } };
struct EMemberAccess : Expr {
    EP obj;
    string memberName;
    bool isArrow = false; // true 代表 ->，false 代表 .
};

struct EIdent : Expr {
    string name;
    Var* var = nullptr;
    bool forceGlobal = false;
    bool isImplicitThis = false; // 类内访问成员时自动加 this->
};
struct EBinOp  : Expr { string op; EP l, r; bool compilerGenerated = false; };
struct EUnOp   : Expr { string op; EP e; };
struct EAssign : Expr { string op; EP l, r; };
struct EIndex  : Expr {
    EP b, i;
    vector<string> expandFields;   // pair/tuple 展开成多层
    vector<EP> multiIndex;         // EInitList 直接展开
};
struct ECast   : Expr { EP e; };
struct EPostOp : Expr { string op; EP e; };
struct ECall : Expr { 
    string name; 
    vector<EP> args; 
    bool isMethodCall = false;
};
struct EInitList : Expr { vector<EP> items; };

struct Var {
    string name;
    Type ty;
    vector<int> dims;
    bool isGlobal = false;
    int offset = 0;
    string label;
};

struct Stmt { int line = 0; virtual ~Stmt() {} };
using SP = unique_ptr<Stmt>;

struct SBlock  : Stmt { vector<SP> body; };
struct SExpr   : Stmt { EP e; };
struct SDecl   : Stmt {
    struct Item { Var* v; EP init; vector<EP> initList; bool hasList = false; };
    vector<Item> items;
};
struct SIf     : Stmt { EP cond; SP thenS, elseS; };
struct SWhile  : Stmt { EP cond; SP body; };
struct SDoWhile: Stmt { SP body; EP cond; };
struct SFor    : Stmt { SP init; EP cond; EP step; SP body; };
struct SReturn : Stmt { EP e; };
struct SBreak  : Stmt {};
struct SContinue: Stmt {};
struct SOutItem{ EP e; string special; };
struct SCout   : Stmt { 
    vector<SOutItem> items; 
    bool isCerr = false;
};
struct SCin    : Stmt { vector<EP> items; };

struct ParamDef {
    Type ty;
    string name;
    shared_ptr<Expr> defaultVal = nullptr; // 记录默认值表达式
};

struct FunctionSig {
    Type ret;
    vector<ParamDef> params; // 替换原来的 vector<Type> params
};

// ============================================================
//  4. 内置库注入
// ============================================================
static const char* BUILTIN_LIB = R"BUILTIN(
static inline void __sf_print_ll(long long v) {
    if (v < 0) { putchar('-'); v = -v; }
    if (v == 0) { putchar('0'); return; }
    char buf[32]; int i = 0;
    while (v > 0) { buf[i++] = '0' + (v % 10); v /= 10; }
    while (i > 0) putchar(buf[--i]);
}
static inline void __sf_print_ull(unsigned long long v) {
    if (v == 0) { putchar('0'); return; }
    char buf[32]; int i = 0;
    while (v > 0) { buf[i++] = '0' + (v % 10); v /= 10; }
    while (i > 0) putchar(buf[--i]);
}
static inline void __sf_fprint_ll(FILE* f, long long v) {
    if (v < 0) { fputc('-', f); v = -v; }
    if (v == 0) { fputc('0', f); return; }
    char buf[32]; int i = 0;
    while (v > 0) { buf[i++] = '0' + (v % 10); v /= 10; }
    while (i > 0) fputc(buf[--i], f);
}
static inline void __sf_fprint_ull(FILE* f, unsigned long long v) {
    if (v == 0) { fputc('0', f); return; }
    char buf[32]; int i = 0;
    while (v > 0) { buf[i++] = '0' + (v % 10); v /= 10; }
    while (i > 0) fputc(buf[--i], f);
}

/* ========== 内置标准库 ========== */
/* ---------- 通用归并排序（O(n log n)） ---------- */
#define __sf_sort_generic(begin, end, LESS_CALL) do { \
    __typeof__((begin) + 0) _b = (begin); \
    __typeof__((end) + 0)   _e = (end); \
    long _n = (long)(_e - _b); \
    if (_n > 1) { \
        __typeof__(*_b) _tmp[_n]; \
        for (long _w = 1; _w < _n; _w *= 2) { \
            for (long _i = 0; _i < _n; _i += 2 * _w) { \
                long _lo = _i; \
                long _mi = (_i + _w < _n) ? (_i + _w) : _n; \
                long _hi = (_i + 2 * _w < _n) ? (_i + 2 * _w) : _n; \
                long _l = _lo, _r = _mi, _k = _lo; \
                while (_l < _mi && _r < _hi) { \
                    if (LESS_CALL(_b[_r], _b[_l])) \
                        _tmp[_k++] = _b[_r++]; \
                    else \
                        _tmp[_k++] = _b[_l++]; \
                } \
                while (_l < _mi) _tmp[_k++] = _b[_l++]; \
                while (_r < _hi) _tmp[_k++] = _b[_r++]; \
            } \
            for (long _i = 0; _i < _n; _i++) _b[_i] = _tmp[_i]; \
        } \
    } \
} while (0)

/* 默认 less / greater 的"比较调用"包装。参数只求值一次，无副作用。 */
#define __sf_less_default(x, y)    ((x) < (y))
#define __sf_greater_default(x, y) ((x) > (y))

#define __sf_sort_asc(begin, end)  __sf_sort_generic(begin, end, __sf_less_default)
#define __sf_sort_desc(begin, end) __sf_sort_generic(begin, end, __sf_greater_default)
#define __sf_sort_cmp(begin, end, cmp) __sf_sort_generic(begin, end, cmp)

#define __sf_reverse(begin, end) do { \
    __typeof__((begin) + 0) _b = (begin); \
    __typeof__((end) + 0)   _e = (end); \
    while (_b < _e - 1) { \
        __typeof__(*_b) _t = *_b; \
        *_b = *(_e - 1); *(_e - 1) = _t; \
        ++_b; --_e; \
    } \
} while (0)

#define __sf_swap(a, b) do { \
    __typeof__(a) _t = (a); \
    (a) = (b); (b) = _t; \
} while (0)

#define __sf_swap_typed(a, b) do { \
    __typeof__(a) _t = (a); \
    (a) = (__typeof__(a))(b); \
    (b) = (__typeof__(b))_t; \
} while (0)

#define __sf_max(a, b) ({ \
    __typeof__(a) _x = (a); \
    __typeof__(b) _y = (b); \
    _x > _y ? _x : _y; \
})

#define __sf_min(a, b) ({ \
    __typeof__(a) _x = (a); \
    __typeof__(b) _y = (b); \
    _x < _y ? _x : _y; \
})

#define __sf_middle(a, b, c) ({ \
    __typeof__(a) _x = (a); \
    __typeof__(b) _y = (b); \
    __typeof__(c) _z = (c); \
    (_x <= _y) ? \
        ((_y <= _z) ? _y : ((_x <= _z) ? _z : _x)) : \
        ((_x <= _z) ? _x : ((_y <= _z) ? _z : _y)); \
})

#define __sf_abs(x) ({ \
    __typeof__(x) _t = (x); \
    _t < 0 ? -_t : _t; \
})

#define __sf_sqrt(x) ({ \
    __typeof__(x) _t = (x); \
    (double)sqrt((double)_t); \
})

#define __sf_fpow(x, y) pow((double)(x), (double)(y))

#define __sf_ipow(b, e) ({ \
    long long _b = (long long)(b); \
    long long _e = (long long)(e); \
    long long _r = 1; \
    if (_e < 0) { fprintf(stderr, "__sf_ipow: negative exponent\n"); abort(); } \
    while (_e > 0) { if (_e & 1) _r *= _b; _b *= _b; _e >>= 1; } \
    (__typeof__(b))_r; \
})

#define __sf_floor(x) ({ \
    __typeof__(x) _t = (x); \
    (long long)floor((double)_t); \
})

#define __sf_ceil(x) ({ \
    __typeof__(x) _t = (x); \
    (long long)ceil((double)_t); \
})

/* ---------- 新增：查找与运算 ---------- */
#define __sf_lower_bound(begin, end, val, LESS_CALL) ({ \
    __typeof__((begin) + 0) _b = (begin); \
    __typeof__((end) + 0)   _e = (end); \
    __typeof__(val) _v = (val); \
    while (_b < _e) { \
        __typeof__(_b) _m = _b + (_e - _b) / 2; \
        if (LESS_CALL(*_m, _v)) _b = _m + 1; \
        else _e = _m; \
    } \
    _b; \
})

#define __sf_upper_bound(begin, end, val, LESS_CALL) ({ \
    __typeof__((begin) + 0) _b = (begin); \
    __typeof__((end) + 0)   _e = (end); \
    __typeof__(val) _v = (val); \
    while (_b < _e) { \
        __typeof__(_b) _m = _b + (_e - _b) / 2; \
        if (LESS_CALL(_v, *_m)) _e = _m; \
        else _b = _m + 1; \
    } \
    _b; \
})

#define __sf_max_element(begin, end, LESS_CALL) ({ \
    __typeof__((begin) + 0) _b = (begin); \
    __typeof__((end) + 0)   _e = (end); \
    __typeof__(_b) _m = _b; \
    if (_b != _e) { \
        for (__typeof__(_b) _i = _b + 1; _i < _e; ++_i) { \
            if (LESS_CALL(*_m, *_i)) _m = _i; \
        } \
    } \
    _m; \
})

#define __sf_min_element(begin, end, LESS_CALL) ({ \
    __typeof__((begin) + 0) _b = (begin); \
    __typeof__((end) + 0)   _e = (end); \
    __typeof__(_b) _m = _b; \
    if (_b != _e) { \
        for (__typeof__(_b) _i = _b + 1; _i < _e; ++_i) { \
            if (LESS_CALL(*_i, *_m)) _m = _i; \
        } \
    } \
    _m; \
})

#define __sf_sum(begin, end) ({ \
    __typeof__((begin) + 0) _b = (begin); \
    __typeof__((end) + 0)   _e = (end); \
    __typeof__(*_b) _s = 0; \
    while (_b < _e) { _s += *_b; ++_b; } \
    _s; \
})

#define __sf_fill(begin, end, val) do { \
    __typeof__((begin) + 0) _b = (begin); \
    __typeof__((end) + 0)   _e = (end); \
    __typeof__(val) _v = (val); \
    while (_b < _e) { *_b = _v; ++_b; } \
} while(0)

/* 字符判断 */
#define __sf_isupper(c) ((c) >= 'A' && (c) <= 'Z')
#define __sf_islower(c) ((c) >= 'a' && (c) <= 'z')
#define __sf_isalpha(c) (__sf_isupper(c) || __sf_islower(c))
#define __sf_isdigit(c) ((c) >= '0' && (c) <= '9')

/* Miller-Rabin 素数判断 */
static inline long long __sf_mul_mod(long long a, long long b, long long m) {
    long long res = 0;
    a %= m;
    while (b > 0) {
        if (b & 1) res = (res + a) % m;
        a = (a * 2) % m;
        b >>= 1;
    }
    return res;
}
static inline long long __sf_pow_mod(long long base, long long exp, long long mod) {
    long long res = 1;
    base %= mod;
    while (exp > 0) {
        if (exp & 1) res = __sf_mul_mod(res, base, mod);
        base = __sf_mul_mod(base, base, mod);
        exp >>= 1;
    }
    return res;
}
static inline int __sf_isprime(long long n) {
    if (n < 2) return 0;
    if (n == 2 || n == 3) return 1;
    if (n % 2 == 0) return 0;
    long long d = n - 1;
    int s = 0;
    while (d % 2 == 0) { d /= 2; s++; }
    long long bases[] = {2, 325, 9375, 28178, 450775, 9780504, 1795265022};
    for (int i = 0; i < 7; i++) {
        long long a = bases[i] % n;
        if (a == 0) continue;
        long long x = __sf_pow_mod(a, d, n);
        if (x == 1 || x == n - 1) continue;
        int comp = 1;
        for (int r = 1; r < s; r++) {
            x = __sf_mul_mod(x, x, n);
            if (x == n - 1) { comp = 0; break; }
        }
        if (comp) return 0;
    }
    return 1;
}
#define __sf_unique(begin, end) ({ \
    __typeof__((begin) + 0) _b = (begin); \
    __typeof__((end) + 0)   _e = (end); \
    __typeof__(_b) _res = _b; \
    if (_b != _e) { \
        while (++_b != _e) { \
            if (!(*_res == *_b)) { \
                *(++_res) = *_b; \
            } \
        } \
        _res = _res + 1; \
    } \
    _res; \
})
#define __sf_shuffle(begin, end, rng) do { \
    __typeof__((begin) + 0) _b = (begin); \
    __typeof__((end) + 0)   _e = (end); \
    long _n = _e - _b; \
    for (long _i = _n - 1; _i > 0; --_i) { \
        long _j = rng() % (_i + 1); \
        __typeof__(*_b) _t = _b[_i]; \
        _b[_i] = _b[_j]; \
        _b[_j] = _t; \
    } \
} while(0)
)BUILTIN";

// ============================================================
//  5. 编译器
// ============================================================
struct Compiler {
    vector<Token> toks;
    int p = 0;
    int optLevel = 0; // 优化等级
    bool suppressWarnings = false; // 不输出警告
    bool warningsAsErrors = false; // 将警告视为错误
    map<string, MacroDef> macros;  // 预处理器宏表
    bool onlineJudge = false;      // -DONLINE_JUDGE=hywoi
    bool keepC = false;            // 调试选项：保留生成的 .c
    vector<unique_ptr<Var>> varPool;
    vector<map<string, Var*>> scopes;
    vector<string> errors;
    vector<string> warnings;
	set<string> calledFunctions;
    set<string> methodFuncs; // 记录类方法
    
    struct RecordDef {
        string name;
        map<string, Var*> members;
        map<string, FunctionSig> methods;
    };

    map<string, RecordDef> records;
    string currentClass = "";
    vector<vector<Var*>> scopeObjects; // 用于记录作用域内定义的对象，以便调用析构

    // C 代码生成
    ostringstream ccode;
    ostringstream cfunc;
	map<string, string> funcCodeMap; // 用 map 记录每个函数的代码
    ostringstream* cw = &cfunc;
    ostringstream typedefs;

    map<string, string> compositeTypes;
    map<string, FunctionSig> userFunctions;
    map<string, Type> builtinFuncs;

    bool inOverloadDef = false;
    int tempId = 0;
    
    // 尝试将表达式求值为常量，成功返回 true 并赋值给 val
    bool evalConstBool(Expr* e, long long& val) {
        if (auto i = dynamic_cast<EIntLit*>(e)) { val = i->v; return true; }
        if (auto b = dynamic_cast<EBoolLit*>(e)) { val = b->v ? 1 : 0; return true; }
        return false;
    }

    // -O2 上下文常量传播：变量 -> 已知常量（含指针指向关系）
    struct CVal {
        enum Kind { UNKNOWN, INT, DOUBLE, ADDR } k = UNKNOWN;
        long long i = 0;
        double d = 0;
        Var* target = nullptr;   // ADDR：所指向的变量
    };
    map<Var*, CVal> constVars;
    bool inLValue = false;

    CVal getConstOf(Var* v) {
        CVal r;
        if (!v) return r;
        auto it = constVars.find(v);
        if (it != constVars.end()) r = it->second;
        return r;
    }

    bool evalConstBin(CVal L, CVal R, const string& op, CVal& out) {
        if (L.k == CVal::ADDR || R.k == CVal::ADDR) return false;
        if (op == "^^") {
            if (L.k == CVal::INT && R.k == CVal::INT) {
                if (R.i < 0) return false;
                long long res = 1, b = L.i, ex = R.i;
                while (ex > 0) { if (ex & 1) res *= b; b *= b; ex >>= 1; }
                out.k = CVal::INT; out.i = res; return true;
            }
            double a = (L.k == CVal::DOUBLE) ? L.d : (double)L.i;
            double b = (R.k == CVal::DOUBLE) ? R.d : (double)R.i;
            out.k = CVal::DOUBLE; out.d = pow(a, b); return true;
        }
        bool bothInt = (L.k == CVal::INT && R.k == CVal::INT);
        if (bothInt) {
            long long a = L.i, b = R.i, r = 0;
            if      (op == "+")  r = a + b;
            else if (op == "-")  r = a - b;
            else if (op == "*")  r = a * b;
            else if (op == "/" && b != 0) r = a / b;
            else if (op == "%" && b != 0) r = a % b;
            else if (op == "<<") r = a << b;
            else if (op == ">>") r = a >> b;
            else if (op == "&")  r = a & b;
            else if (op == "|")  r = a | b;
            else if (op == "^")  r = a ^ b;
            else if (op == "<")  r = a < b;
            else if (op == ">")  r = a > b;
            else if (op == "<=") r = a <= b;
            else if (op == ">=") r = a >= b;
            else if (op == "==" || op == "===") r = a == b;
            else if (op == "!=" || op == "!==") r = a != b;
            else return false;
            out.k = CVal::INT; out.i = r; return true;
        }
        double a = (L.k == CVal::DOUBLE) ? L.d : (double)L.i;
        double b = (R.k == CVal::DOUBLE) ? R.d : (double)R.i;
        if (op == "<")  { out.k = CVal::INT; out.i = a <  b; return true; }
        if (op == ">")  { out.k = CVal::INT; out.i = a >  b; return true; }
        if (op == "<=") { out.k = CVal::INT; out.i = a <= b; return true; }
        if (op == ">=") { out.k = CVal::INT; out.i = a >= b; return true; }
        if (op == "==" || op == "===") { out.k = CVal::INT; out.i = a == b; return true; }
        if (op == "!=" || op == "!==") { out.k = CVal::INT; out.i = a != b; return true; }
        double r = 0;
        if      (op == "+") r = a + b;
        else if (op == "-") r = a - b;
        else if (op == "*") r = a * b;
        else if (op == "/") { if (b == 0) return false; r = a / b; }
        else return false;
        out.k = CVal::DOUBLE; out.d = r; return true;
    }

    bool evalConstVal(Expr* e, CVal& out) {
        if (optLevel < 2 || !e) return false;
        if (auto i = dynamic_cast<EIntLit*>(e)) {
            out.k = CVal::INT; out.i = i->v; return true;
        }
        if (auto d = dynamic_cast<EDblLit*>(e)) {
            out.k = CVal::DOUBLE; out.d = d->v; return true;
        }
        if (auto b = dynamic_cast<EBoolLit*>(e)) {
            out.k = CVal::INT; out.i = b->v ? 1 : 0; return true;
        }
        if (auto id = dynamic_cast<EIdent*>(e)) {
            if (id->isImplicitThis) return false;
            out = getConstOf(id->var);
            return out.k != CVal::UNKNOWN;
        }
        if (auto u = dynamic_cast<EUnOp*>(e)) {
            if (u->op == "&") {
                if (auto id = dynamic_cast<EIdent*>(u->e.get())) {
                    out.k = CVal::ADDR; out.target = id->var; return true;
                }
                return false;
            }
            if (u->op == "*") {
                CVal inner;
                if (!evalConstVal(u->e.get(), inner)) return false;
                if (inner.k != CVal::ADDR || !inner.target) return false;
                out = getConstOf(inner.target);
                return out.k != CVal::UNKNOWN;
            }
            if (u->op == "-" || u->op == "!" || u->op == "~") {
                CVal v;
                if (!evalConstVal(u->e.get(), v)) return false;
                if (v.k == CVal::INT) {
                    out.k = CVal::INT;
                    if (u->op == "-") out.i = -v.i;
                    else if (u->op == "!") out.i = !v.i;
                    else out.i = ~v.i;
                    return true;
                }
                if (v.k == CVal::DOUBLE && u->op == "-") {
                    out.k = CVal::DOUBLE; out.d = -v.d; return true;
                }
            }
            return false;
        }
        if (auto bin = dynamic_cast<EBinOp*>(e)) {
            CVal L, R;
            if (!evalConstVal(bin->l.get(), L) || !evalConstVal(bin->r.get(), R)) return false;
            return evalConstBin(L, R, bin->op, out);
        }
        if (auto c = dynamic_cast<ECast*>(e)) {
            CVal v;
            if (!evalConstVal(c->e.get(), v)) return false;
            if (v.k == CVal::ADDR) return false;
            if (c->ty.isDouble()) {
                out.k = CVal::DOUBLE;
                out.d = (v.k == CVal::DOUBLE) ? v.d : (double)v.i;
                return true;
            }
            if (c->ty.isIntLike()) {
                out.k = CVal::INT;
                out.i = (v.k == CVal::DOUBLE) ? (long long)v.d : v.i;
                return true;
            }
        }
        return false;
    }

    string genConstC(const CVal& v) {
        if (v.k == CVal::INT) {
            if (v.i >= 0 && v.i <= 2147483647LL) return to_string(v.i);
            return to_string(v.i) + "LL";
        }
        if (v.k == CVal::DOUBLE) {
            ostringstream os;
            os << setprecision(17) << v.d;
            string r = os.str();
            if (r.find_first_of(".eE") == string::npos) r += ".0";
            return r;
        }
        return "";
    }

    // ---------- 记号辅助 ----------
    Token& tk(int k = 0) { return toks[min((size_t)(p + k), toks.size() - 1)]; }
    bool is(TK k) { return tk().k == k; }
    bool eat(TK k) { if (is(k)) { p++; return true; } return false; }
    void expect(TK k, const string& what) {
        if (!eat(k)) error("第 " + to_string(tk().line) + " 行: 期望 " + what + "，但遇到 " + tkDesc(tk()));
    }
    void error(const string& s) { errors.push_back("错误：" + s); }
    void warn(const string& s) { warnings.push_back("警告：" + s); }

    // ---------- 类型 tag ----------
    string typeTag(const Type& t) {
        string s;
        switch (t.b) {
            case BT::BOOL: s = "b"; break;
			case BT::CHAR: s = "c"; break;
            case BT::INT:  s = t.isUnsigned ? "u" : "i"; break;
            case BT::LL:   s = t.isUnsigned ? "ull" : "ll"; break;
            case BT::DOUBLE: s = "d"; break;
            case BT::PAIR:
                s = "P";
                for (auto& a : t.args) s += "_" + typeTag(a);
                break;
            case BT::TUPLE:
                s = "T" + to_string(t.args.size());
                for (auto& a : t.args) s += "_" + typeTag(a);
                break;
            case BT::STRUCT: s = "S_" + t.structName; break;
            default: s = "v"; break;
        }
        s += string(t.ptr, 'p');
        return s;
    }

    string ensureCompositeType(const Type& t) {
        string tag = typeTag(t);
        auto it = compositeTypes.find(tag);
        if (it != compositeTypes.end()) return it->second;
        string name = "__sf_" + tag;
        compositeTypes[tag] = name;
        if (t.b == BT::PAIR) {
            typedefs << "typedef struct { "
                     << ctypeName(t.args[0]) << " first; "
                     << ctypeName(t.args[1]) << " second; } "
                     << name << ";\n";
        } else {
            typedefs << "typedef struct { ";
            for (size_t i = 0; i < t.args.size(); i++)
                typedefs << ctypeName(t.args[i]) << " v" << (i + 1) << "; ";
            typedefs << "} " << name << ";\n";
        }
        return name;
    }

    // 深拷贝函数
    EP cloneExpr(Expr* e) {
        if (!e) return nullptr;
        if (auto x = dynamic_cast<EIntLit*>(e)) return make_unique<EIntLit>(x->v);
        if (auto x = dynamic_cast<EDblLit*>(e)) return make_unique<EDblLit>(x->v);
        if (auto x = dynamic_cast<EBoolLit*>(e)) return make_unique<EBoolLit>(x->v);
        if (auto x = dynamic_cast<EStrLit*>(e)) return make_unique<EStrLit>(x->s);
        if (auto x = dynamic_cast<EIdent*>(e)) {
            auto res = make_unique<EIdent>();
            res->name = x->name; res->var = x->var; res->forceGlobal = x->forceGlobal;
            res->isImplicitThis = x->isImplicitThis; res->ty = x->ty;
            return res;
        }
        if (auto x = dynamic_cast<EBinOp*>(e)) {
            auto res = make_unique<EBinOp>();
            res->op = x->op; res->l = cloneExpr(x->l.get()); res->r = cloneExpr(x->r.get());
            res->ty = x->ty; res->compilerGenerated = x->compilerGenerated;
            return res;
        }
        if (auto x = dynamic_cast<EUnOp*>(e)) {
            auto res = make_unique<EUnOp>();
            res->op = x->op; res->e = cloneExpr(x->e.get()); res->ty = x->ty;
            return res;
        }
        if (auto x = dynamic_cast<ECast*>(e)) {
            auto res = make_unique<ECast>();
            res->e = cloneExpr(x->e.get()); res->ty = x->ty;
            return res;
        }
        return make_unique<EIntLit>(0); // 兜底
    }
    vector<ParamDef> cloneParams(const vector<ParamDef>& params) {
        vector<ParamDef> res;
        for (const auto& pd : params) {
            ParamDef newPd;
            newPd.ty = pd.ty;
            newPd.name = pd.name;
            if (pd.defaultVal) {
                newPd.defaultVal = cloneExpr(pd.defaultVal.get()); // 深拷贝默认值
            }
            res.push_back(std::move(newPd));
        }
        return res;
    }

    string ctypeName(const Type& t) {
        string base;
        switch (t.b) {
            case BT::BOOL: base = "int"; break;
            case BT::CHAR: base = "char"; break;
            case BT::INT:  base = t.isUnsigned ? "unsigned int" : "int"; break;
            case BT::LL:   base = t.isUnsigned ? "unsigned long long" : "long long"; break;
            case BT::DOUBLE: base = "double"; break;
            case BT::VOID: base = "void"; break;
            case BT::PAIR: base = ensureCompositeType(t); break;
            case BT::TUPLE: base = ensureCompositeType(t); break;
            case BT::STRUCT: base = t.structName; break; // 直接返回类名
        }
        string qualifier = t.isConst ? "const " : "";
        if (t.ptr == 0) return qualifier + base;
        return qualifier + base + " " + string(t.ptr, '*');
    }

    string escapeCString(const string& s) {
        string r;
        for (size_t i = 0; i < s.size(); i++) {
            char c = s[i];
            if (c == '\n') r += "\\n";
            else if (c == '\t') r += "\\t";
            else if (c == '\r') r += "\\r";
            else if (c == '\\') r += "\\\\";
            else if (c == '"') r += "\\\"";
            else if ((unsigned char)c < 32) {
                char buf[8]; sprintf(buf, "\\%03o", (unsigned char)c); r += buf;
            } else r += c;
        }
        return r;
    }

    // ---------- 预处理器辅助 ----------
    static string trimPP(const string& s) {
        size_t a = s.find_first_not_of(" \t\r\n");
        if (a == string::npos) return "";
        size_t b = s.find_last_not_of(" \t\r\n");
        return s.substr(a, b - a + 1);
    }

    static bool ppIdentStart(char c) { return isalpha((unsigned char)c) || c == '_'; }
    static bool ppIdentChar(char c)  { return isalnum((unsigned char)c) || c == '_'; }

    // 去掉注释但保留字符串/字符字面量；注释部分替换成空格以维持列位置
    string stripLineComments(const string& line, bool& inBlock) {
        string out;
        out.reserve(line.size());
        bool inStr = false, inChr = false, esc = false;
        for (size_t i = 0; i < line.size(); i++) {
            char c = line[i];
            if (inBlock) {
                if (c == '*' && i + 1 < line.size() && line[i + 1] == '/') {
                    inBlock = false; out += "  "; i++;
                } else out += ' ';
                continue;
            }
            if (esc) { out += c; esc = false; continue; }
            if (inStr || inChr) {
                out += c;
                if (c == '\\') esc = true;
                else if (inStr && c == '"') inStr = false;
                else if (inChr && c == '\'') inChr = false;
                continue;
            }
            if (c == '"') { inStr = true; out += c; continue; }
            if (c == '\'') { inChr = true; out += c; continue; }
            if (c == '/' && i + 1 < line.size() && line[i + 1] == '/') break;
            if (c == '/' && i + 1 < line.size() && line[i + 1] == '*') {
                inBlock = true; out += "  "; i++; continue;
            }
            out += c;
        }
        return out;
    }

    // 查找独立标识符（左右都不是标识符字符）
    static bool findIdent(const string& s, const string& name, size_t pos, size_t& start, size_t& len) {
        while (pos < s.size()) {
            size_t k = s.find(name, pos);
            if (k == string::npos) return false;
            bool leftOk  = (k == 0) || !ppIdentChar(s[k - 1]);
            size_t e = k + name.size();
            bool rightOk = (e >= s.size()) || !ppIdentChar(s[e]);
            if (leftOk && rightOk) { start = k; len = name.size(); return true; }
            pos = k + name.size();
        }
        return false;
    }

    // 展开 text 中从 start 开始的一次宏调用
    bool expandMacroOnce(string& text, size_t start, const MacroDef& md) {
        size_t nameEnd = start + md.name.size();
        size_t after = nameEnd;
        vector<string> args;
        if (!md.params.empty()) {
            size_t q = nameEnd;
            while (q < text.size() && isspace((unsigned char)text[q])) q++;
            if (q >= text.size() || text[q] != '(') return false;
            int nest = 0;
            size_t argStart = q + 1;
            bool inStr = false, inChr = false, esc = false;
            size_t r = q;
            for (; r < text.size(); r++) {
                char c = text[r];
                if (esc) { esc = false; continue; }
                if (inStr || inChr) {
                    if (c == '\\') esc = true;
                    else if (inStr && c == '"') inStr = false;
                    else if (inChr && c == '\'') inChr = false;
                    continue;
                }
                if (c == '"') { inStr = true; continue; }
                if (c == '\'') { inChr = true; continue; }
                if (c == '(') nest++;
                else if (c == ')') {
                    nest--;
                    if (nest == 0) {
                        string a = trimPP(text.substr(argStart, r - argStart));
                        if (!(md.params.size() == 1 && md.params[0].empty() && a.empty()))
                            args.push_back(a);
                        break;
                    }
                } else if (c == ',' && nest == 1) {
                    args.push_back(trimPP(text.substr(argStart, r - argStart)));
                    argStart = r + 1;
                }
            }
            if (r >= text.size()) return false;
            after = r + 1;
            if (args.size() != md.params.size()) return false;
        }
        string rep = md.body;
        for (size_t i = 0; i < md.params.size(); i++) {
            const string& pa = md.params[i];
            if (pa.empty()) continue;
            size_t ps = 0, st, ln;
            while (findIdent(rep, pa, ps, st, ln)) {
                rep.replace(st, ln, args[i]);
                ps = st + args[i].size();
            }
        }
        text.replace(start, after - start, rep);
        return true;
    }

    // 递归展开一行中的所有宏；跳过字符串/字符字面量
    string expandMacros(const string& line, int depth = 0) {
        if (depth > 32) return line;
        string text = line;
        bool changed = false;
        vector<string> names;
        for (auto& kv : macros) names.push_back(kv.first);
        sort(names.begin(), names.end(), [&](const string& a, const string& b) {
            bool pa = !macros[a].params.empty(), pb = !macros[b].params.empty();
            if (pa != pb) return pa > pb;       // 函数式宏优先
            return a.size() > b.size();         // 长名字优先
        });
        for (const string& nm : names) {
            size_t pos = 0, st, ln;
            int guard = 0;
            while (findIdent(text, nm, pos, st, ln)) {
                if (++guard > 2000) break;
                string before = text.substr(0, st);
                int sq = 0, dq = 0;
                for (char c : before) {
                    if (c == '"') dq ^= 1;
                    else if (c == '\'') sq ^= 1;
                }
                if (sq || dq) { pos = st + ln; continue; } // 字面量内部不展开
                if (expandMacroOnce(text, st, macros[nm])) { changed = true; pos = st; }
                else pos = st + ln;
            }
        }
        if (changed) return expandMacros(text, depth + 1);
        return text;
    }

    void ppError(int lineNo, const string& msg) {
        errors.push_back("预处理错误：第 " + to_string(lineNo) + " 行：" + msg);
    }

    bool ppDefine(const string& rest, int lineNo) {
        string s = trimPP(rest);
        size_t i = 0;
        while (i < s.size() && ppIdentChar(s[i])) i++;
        string name = s.substr(0, i);
        if (name.empty()) { ppError(lineNo, "#define 缺少宏名"); return false; }
        if (name == "ONLINE_JUDGE") { ppError(lineNo, "不允许手动定义 ONLINE_JUDGE"); return false; }
        MacroDef md; md.name = name;
        if (i < s.size() && s[i] == '(') {
            size_t j = s.find(')', i + 1);
            if (j == string::npos) { ppError(lineNo, "#define " + name + " 的参数列表缺少 )"); return false; }
            string ps = s.substr(i + 1, j - i - 1);
            size_t a = 0;
            while (a < ps.size()) {
                while (a < ps.size() && (ps[a] == ' ' || ps[a] == '\t' || ps[a] == ',')) a++;
                if (a >= ps.size()) break;
                size_t b = a;
                while (b < ps.size() && ppIdentChar(ps[b])) b++;
                md.params.push_back(ps.substr(a, b - a));
                a = b;
            }
            i = j + 1;
        }
        md.body = trimPP(s.substr(i));
        macros[name] = md;
        return true;
    }

    bool ppUndef(const string& rest, int lineNo) {
        string name = trimPP(rest);
        if (name == "ONLINE_JUDGE") { ppError(lineNo, "不允许手动取消定义 ONLINE_JUDGE"); return false; }
        macros.erase(name);
        return true;
    }

    // #pragma 仅支持本编译器已有的编译选项；不能触碰 ONLINE_JUDGE
    void ppPragma(const string& rest, int lineNo) {
        if (onlineJudge) { ppError(lineNo, "ONLINE_JUDGE 环境下不允许使用 #pragma"); return; }
        string s = trimPP(rest);
        string low = s;
        for (char& c : low) c = (char)tolower((unsigned char)c);
        if (low.find("online_judge") != string::npos) {
            ppError(lineNo, "不允许通过 #pragma 开启或关闭 ONLINE_JUDGE"); return;
        }
        // #pragma O2 / #pragma -O2 / #pragma optimize(2) / #pragma GCC optimize("O2")
        int lv = -1; size_t best = string::npos;
        for (int k = 0; k <= 2; k++) {
            string pat = "o" + to_string(k);
            size_t q = low.find(pat);
            if (q != string::npos && q < best) { best = q; lv = k; }
        }
        if (lv >= 0 && (low.find("optimize") != string::npos ||
                        low.find("++g") != string::npos || trimPP(s).size() <= 4)) {
            optLevel = lv; return;
        }
        if (low == "w" || low == "-w" || low.find("nowarn") != string::npos) {
            suppressWarnings = true; return;
        }
        if (low.find("werror") != string::npos) { warningsAsErrors = true; return; }
        if (low.compare(0, 6, "define") == 0) { ppDefine(s.substr(6), lineNo); return; }
        if (low.compare(0, 6, "undef ") == 0) { ppUndef(s.substr(6), lineNo); return; }
        if (low.size() > 1 && low[0] == 'd' && low[1] != ' ') { ppDefine(s.substr(1), lineNo); return; }
        if (low.size() > 1 && low[0] == 'u') { ppUndef(s.substr(1), lineNo); return; }
        // 其它 pragma 直接忽略（本编译器无需支持）
    }

    // 返回 false 表示预处理阶段 CE
    bool preprocess(const string& src, string& out) {
        out.clear();
        bool inBlock = false;
        istringstream in(src);
        string line;
        int lineNo = 0;
        while (getline(in, line)) {
            lineNo++;
            if (!line.empty() && line.back() == '\r') line.pop_back();
            string clean = stripLineComments(line, inBlock);
            size_t a = clean.find_first_not_of(" \t");
            if (a != string::npos && clean[a] == '#') {
                string rest = trimPP(clean.substr(a + 1));
                size_t sp = rest.find_first_of(" \t");
                string dir = (sp == string::npos) ? rest : rest.substr(0, sp);
                string arg = (sp == string::npos) ? "" : trimPP(rest.substr(sp + 1));
                for (char& c : dir) c = (char)tolower((unsigned char)c);
                if (dir == "define") ppDefine(arg, lineNo);
                else if (dir == "undef") ppUndef(arg, lineNo);
                else if (dir == "pragma") ppPragma(arg, lineNo);
                // include 等其它指令沿用旧行为：忽略，保留空行以对齐行号
                out += "\n";
            } else {
                string r = trimPP(clean);
                if (r.compare(0, 5, "using") == 0) {
                    size_t sp = r.find_first_not_of(" \t", 5);
                    if (sp != string::npos && r.compare(sp, 9, "namespace") == 0) {
                        out += "\n"; continue;
                    }
                }
                out += expandMacros(clean) + "\n";
            }
        }
        return errors.empty();
    }

    // ---------- 类型解析 ----------
    bool isTypeStart() {
        if (is(TK::K_CONST)) return true;
        return is(TK::K_INT) || is(TK::K_BOOL) || is(TK::K_CHAR) || is(TK::K_DOUBLE) ||
               is(TK::K_LONG) || is(TK::K_VOID) || is(TK::K_UNSIGNED) ||
               (is(TK::ID) && records.count(tk().s)) ||
               (is(TK::ID) && (tk().s == "pair" || tk().s == "tuple") && tk(1).k == TK::LT);
    }

    bool tryParseType(Type& t, bool allowPtr = true) {
        if (is(TK::K_CONST)) { p++; t.isConst = true; }
        if (is(TK::K_UNSIGNED)) {
            p++;
            t.isUnsigned = true;
            if (is(TK::K_INT)) { p++; t.b = BT::INT; }
            else if (is(TK::K_LONG)) {
                p++;
                if (is(TK::K_LONG)) p++;
                t.b = BT::LL;
            } else if (is(TK::K_BOOL) || is(TK::K_DOUBLE) || is(TK::K_VOID)) {
                if (is(TK::K_DOUBLE)) { p++; t.b = BT::DOUBLE; }
                else if (is(TK::K_BOOL)) { p++; t.b = BT::BOOL; }
                else { p++; t.b = BT::VOID; }
                t.isUnsigned = false;
            } else t.b = BT::INT;
        } 
        else if (is(TK::K_INT)) { p++; t.b = BT::INT; }
        else if (is(TK::K_BOOL)) { p++; t.b = BT::BOOL; }
        else if (is(TK::K_CHAR)) { p++; t.b = BT::CHAR; }
        else if (is(TK::K_DOUBLE)) { p++; t.b = BT::DOUBLE; }
        else if (is(TK::K_LONG)) { p++; if (is(TK::K_LONG)) p++; t.b = BT::LL; }
        else if (is(TK::K_VOID)) { p++; t.b = BT::VOID; }
        // 识别 pair 和 tuple
        else if (is(TK::ID) && (tk().s == "pair" || tk().s == "tuple") && tk(1).k == TK::LT) {
            string kw = tk().s;
            p += 2;
            t.b = (kw == "pair") ? BT::PAIR : BT::TUPLE;
            while (true) {
                Type elem;
                if (!tryParseType(elem)) break;
                t.args.push_back(elem);
                if (!is(TK::COMMA)) break;
                p++;
            }
            if (is(TK::GT)) p++;
            else if (is(TK::SHR)) {
                toks[p].k = TK::GT;
                Token nt; nt.k = TK::GT; nt.line = toks[p].line;
                toks.insert(toks.begin() + p + 1, nt);
                p++;
            } else error("模板参数缺少 >");
        }
        // 识别用户自定义的 struct / class 名称
        else if (is(TK::ID) && records.count(tk().s)) {
            t.b = BT::STRUCT;
            t.structName = tk().s;
            p++;
        }
        else return false; // 不是类型

        if (is(TK::K_CONST)) { p++; t.isConst = true; } // 支持 int const x

        if (allowPtr) {
            while (is(TK::STAR)) { p++; t.ptr++; }
        }
        return true;
    }

    // ---------- 作用域 ----------
    Var* lookup(const string& name) {
        for (int i = (int)scopes.size() - 1; i >= 0; i--) {
            auto it = scopes[i].find(name);
            if (it != scopes[i].end()) return it->second;
        }
        return nullptr;
    }
    Var* newVar(const string& name, const Type& t, const vector<int>& dims, bool global) {
        auto v = make_unique<Var>();
        v->name = name; v->ty = t; v->dims = dims; v->isGlobal = global;
        Var* raw = v.get();
        varPool.push_back(move(v));
        return raw;
    }

    // ==========================================================
    //  表达式解析
    // ==========================================================
    EP parseExpr() { return parseAssign(); }

    bool isLValue(Expr* e) {
        if (dynamic_cast<EIdent*>(e) || dynamic_cast<EIndex*>(e)) return true;
        if (auto u = dynamic_cast<EUnOp*>(e)) return u->op == "*";
        return false;
    }

    EP parseAssign() {
        EP left = parseOr();
        if (is(TK::ASSIGN) || is(TK::PLUSEQ) || is(TK::MINUSEQ) || is(TK::STAREQ) ||
            is(TK::SLASHEQ) || is(TK::PERCENTEQ) || is(TK::AMPEQ) || is(TK::PIPEEQ) ||
            is(TK::CARETEQ) || is(TK::SHLEQ) || is(TK::SHREQ)) {
            string op = tk().s; int ln = tk().line;
            p++;
            if (!isLValue(left.get())) error("第 " + to_string(ln) + " 行: 赋值左侧不是左值");
            auto e = make_unique<EAssign>();
            e->op = op; e->l = move(left); e->r = parseAssign();
            e->ty = e->l->ty; e->line = ln;
            // 检查 void 赋值
            if (e->r->ty.isVoid()) {
                error("第 " + to_string(ln) + " 行: 赋值号右侧不能是 void 类型");
            }
            if (e->ty.isVoid()) e->ty.b = BT::INT;
            return e;
        }
        return left;
    }

    EP parseOr() {
        EP l = parseAnd();
        while (is(TK::OROR)) { int ln = tk().line; p++;
            auto e = make_unique<EBinOp>();
            e->op = "||"; e->l = move(l); e->r = parseAnd();
            e->ty.b = BT::BOOL; e->line = ln;
            l = move(e);
        }
        return l;
    }
    EP parseAnd() {
        EP l = parseBitOr();
        while (is(TK::ANDAND)) { int ln = tk().line; p++;
            auto e = make_unique<EBinOp>();
            e->op = "&&"; e->l = move(l); e->r = parseBitOr();
            e->ty.b = BT::BOOL; e->line = ln;
            l = move(e);
        }
        return l;
    }
    EP parseBitOr() {
        EP l = parseBitXor();
        while (is(TK::PIPE)) { int ln = tk().line; p++;
            auto e = make_unique<EBinOp>();
            e->op = "|"; e->l = move(l); e->r = parseBitXor();
            e->ty = e->l->ty; e->line = ln;
            if (e->l->ty.isDouble() || e->r->ty.isDouble())
                error("第 " + to_string(ln) + " 行: 位运算不支持 double");
            l = move(e);
        }
        return l;
    }
    EP parseBitXor() {
        EP l = parseBitAnd();
        while (is(TK::CARET)) { int ln = tk().line; p++;
            auto e = make_unique<EBinOp>();
            e->op = "^"; e->l = move(l); e->r = parseBitAnd();
            e->ty = e->l->ty; e->line = ln;
            if (e->l->ty.isDouble() || e->r->ty.isDouble())
                error("第 " + to_string(ln) + " 行: 位运算不支持 double");
            l = move(e);
        }
        return l;
    }
    EP parseBitAnd() {
        EP l = parseEq();
        while (is(TK::AMP)) { int ln = tk().line; p++;
            auto e = make_unique<EBinOp>();
            e->op = "&"; e->l = move(l); e->r = parseEq();
            e->ty = e->l->ty; e->line = ln;
            if (e->l->ty.isDouble() || e->r->ty.isDouble())
                error("第 " + to_string(ln) + " 行: 位运算不支持 double");
            l = move(e);
        }
        return l;
    }
    EP parseEq() {
        EP l = parseRel();
        while (is(TK::EQ) || is(TK::NE) || is(TK::SEQ) || is(TK::SNE)) {
            string op = tk().s; int ln = tk().line; p++;
            auto e = make_unique<EBinOp>();
            e->op = op; e->l = move(l); e->r = parseRel();
            e->ty.b = BT::BOOL; e->line = ln;
            
            // 对于 === 和 !==，如果在编译期类型不同，可以直接折叠为 false/true
            if (op == "===" && e->l->ty != e->r->ty) {
                l = make_unique<EIntLit>(0);
                continue;
            }
            if (op == "!==" && e->l->ty != e->r->ty) {
                l = make_unique<EIntLit>(1);
                continue;
            }
            
            l = move(e);
        }
        return l;
    }
    EP parseRel() {
        EP l = parseShift();
        while (is(TK::LT) || is(TK::GT) || is(TK::LE) || is(TK::GE)) {
            string op = tk().s; int ln = tk().line; p++;
            auto e = make_unique<EBinOp>();
            e->op = op; e->l = move(l); e->r = parseShift();
            e->ty.b = BT::BOOL; e->line = ln;
            l = move(e);
        }
        return l;
    }
    EP parseShift() {
        EP l = parseAdd();
        while (is(TK::SHL) || is(TK::SHR)) {
            string op = tk().s; int ln = tk().line; p++;
            auto e = make_unique<EBinOp>();
            e->op = op; e->l = move(l); e->r = parseAdd();
            e->ty = e->l->ty; e->line = ln;
            if (e->l->ty.isDouble() || e->r->ty.isDouble())
                error("第 " + to_string(ln) + " 行: 位移不支持 double");
            l = move(e);
        }
        return l;
    }
    EP parseAdd() {
        EP l = parseMul();
        while (is(TK::PLUS) || is(TK::MINUS)) {
            string op = tk().s; int ln = tk().line; p++;
            auto e = make_unique<EBinOp>();
            e->op = op; e->l = move(l); e->r = parseMul();
            if (e->l->ty.isDouble() || e->r->ty.isDouble()) e->ty.b = BT::DOUBLE;
            else e->ty = e->l->ty;
            e->line = ln;
            l = move(e);
        }
        return l;
    }
    EP parsePow() {
        EP l = parseUnary();
        if (is(TK::POW)) {
            int ln = tk().line; p++;
            auto e = make_unique<EBinOp>();
            e->op = "^^";
            e->l = move(l);
            e->r = parsePow();                 // 右结合：2^^3^^2 == 2^^(3^^2)
            e->ty = e->l->ty;
            if (e->l->ty.isDouble() || e->r->ty.isDouble()) e->ty.b = BT::DOUBLE;
            e->line = ln;
            // 整数幂只支持非负整数指数；浮点幂交给 math.h 的 pow
            if (auto lit = dynamic_cast<EIntLit*>(e->r.get())) {
                if (lit->v < 0 && !e->ty.isDouble()) {
                    error("第 " + to_string(ln) + " 行: 整数幂的指数不可以是负数");
                }
            }
            return e;
        }
        return l;
    }

    EP parseMul() {
        EP l = parsePow();
        while (is(TK::STAR) || is(TK::SLASH) || is(TK::PERCENT)) {
            string op = tk().s; int ln = tk().line; p++;
            auto e = make_unique<EBinOp>();
            e->op = op; e->l = move(l); e->r = parsePow();
            if (e->l->ty.isDouble() || e->r->ty.isDouble()) e->ty.b = BT::DOUBLE;
            else e->ty = e->l->ty;
            e->line = ln;
            if (op == "%" && e->ty.isDouble())
                error("第 " + to_string(ln) + " 行: double 不支持 % 运算");
            l = move(e);
        }
        return l;
    }

    EP parseUnary() {
        if (is(TK::PLUS)) { p++; return parseUnary(); }
        if (is(TK::MINUS)) {
            int ln = tk().line; p++;
            auto e = make_unique<EUnOp>();
            e->op = "-"; e->e = parseUnary(); e->ty = e->e->ty; e->line = ln;
            return e;
        }
        if (is(TK::NOT)) {
            int ln = tk().line; p++;
            auto e = make_unique<EUnOp>();
            e->op = "!"; e->e = parseUnary(); e->ty.b = BT::BOOL; e->line = ln;
            return e;
        }
        if (is(TK::TILDE)) {
            int ln = tk().line; p++;
            auto e = make_unique<EUnOp>();
            e->op = "~"; e->e = parseUnary(); e->ty = e->e->ty; e->line = ln;
            if (e->ty.isDouble()) error("第 " + to_string(ln) + " 行: ~ 不支持 double");
            return e;
        }
        if (is(TK::STAR)) {
            int ln = tk().line; p++;
            auto e = make_unique<EUnOp>();
            e->op = "*"; e->e = parseUnary();
            e->ty = e->e->ty;
            if (e->ty.ptr > 0) e->ty.ptr--;
            else error("第 " + to_string(ln) + " 行: 对非指针解引用");
            e->line = ln;
            return e;
        }
        if (is(TK::AMP)) {
            int ln = tk().line; p++;
            auto e = make_unique<EUnOp>();
            e->op = "&"; e->e = parseUnary(); e->ty = e->e->ty; e->ty.ptr++; e->line = ln;
            return e;
        }
        if (is(TK::INC) || is(TK::DEC)) {
            int ln = tk().line; string op = tk().s; p++;
            auto e = make_unique<EUnOp>();
            e->op = op; e->e = parseUnary(); e->ty = e->e->ty; e->line = ln;
            return e;
        }
        // 显式转换 (type)expr
        if (is(TK::LP)) {
            int save = p;
            int ln = tk().line;
            p++;
            Type t;
            if (tryParseType(t) && is(TK::RP)) {
                p++;
                auto e = make_unique<ECast>();
                e->e = parseUnary();
                e->ty = t; e->line = ln;
                return e;
            }
            p = save;
        }
        return parsePostfix();
    }

    EP parsePostfix() {
        EP e = parsePrimary();
        while (true) {
            // 1. 处理下标 []
            if (is(TK::LSB)) {
                int ln = tk().line; p++;
                EP idx = parseExpr();
                expect(TK::RSB, "]");
                auto ix = make_unique<EIndex>();
                ix->b = move(e);
                ix->line = ln;

                // 1[a] 换位与警告
                if (ix->b->ty.ptr == 0 && idx->ty.ptr > 0) {
                    // 只要触发了交换，就说明标量在前面
                    warn("第 " + to_string(ln) + " 行: 形如 '1[a]' 的下标写法，建议将指针放在左侧");
                    swap(ix->b, idx);
                }

                // pair/tuple 下标
                if (idx->ty.isPair() || idx->ty.isTuple()) {
                    ix->i = move(idx);
                    if (ix->i->ty.isPair())
                        ix->expandFields = {"first", "second"};
                    else {
                        for (size_t k = 0; k < ix->i->ty.args.size(); k++)
                            ix->expandFields.push_back("v" + to_string(k + 1));
                    }
                    int n = ix->expandFields.size();
                    if (ix->b->ty.ptr < n) {
                        error("第 " + to_string(ln) + " 行: 维度不足，无法展开 " + to_string(n) + " 层");
                        ix->ty.b = BT::INT;
                    } else {
                        ix->ty = ix->b->ty;
                        ix->ty.ptr -= n;
                    }
                }
                // {} 下标
                else if (auto il = dynamic_cast<EInitList*>(idx.get())) {
                    for (auto& item : il->items) ix->multiIndex.push_back(move(item));
                    int n = ix->multiIndex.size();
                    if (ix->b->ty.ptr < n) {
                        error("第 " + to_string(ln) + " 行: 维度不足，无法展开 " + to_string(n) + " 层");
                        ix->ty.b = BT::INT;
                    } else {
                        ix->ty = ix->b->ty;
                        ix->ty.ptr -= n;
                    }
                } else {
                    ix->i = move(idx);
                    if (ix->b->ty.ptr > 0) {
                        ix->ty = ix->b->ty;
                        ix->ty.ptr--;
                    } else {
                        error("第 " + to_string(ln) + " 行: 对非指针/数组下标");
                        ix->ty.b = BT::INT;
                    }
                }
                e = move(ix);
                continue; // 处理完进入下一轮
            }
            
            // 2. 处理后缀 ++ 和 --
            if (is(TK::INC) || is(TK::DEC)) {
                int ln = tk().line; string op = tk().s; p++;
                auto po = make_unique<EPostOp>();
                po->op = op; po->e = move(e); po->ty = po->e->ty; po->line = ln;
                e = move(po);
                continue; // 处理完进入下一轮
            }
            
            // 3. 处理函数调用 ()
            if (is(TK::LP)) {
                int ln = tk().line; p++;
                auto call = make_unique<ECall>();
                if (auto id = dynamic_cast<EIdent*>(e.get())) call->name = id->name;
                call->ty.b = BT::INT; call->line = ln;

                if (auto ma = dynamic_cast<EMemberAccess*>(e.get())) {
                    call->name = ma->memberName;
                    call->args.insert(call->args.begin(), std::move(ma->obj)); 
                    call->isMethodCall = true;
                }

                // 获取函数签名（为了知道参数名和默认值）
                FunctionSig* sig = nullptr;
                if (call->isMethodCall) {
                    if (!call->args.empty()) {
                        Type objTy = call->args[0]->ty;
                        if (objTy.ptr > 0) objTy.ptr--;
                        if (objTy.isStruct() && records.count(objTy.structName)) {
                            auto& methods = records[objTy.structName].methods;
                            if (methods.count(call->name)) sig = &methods[call->name];
                        }
                    }
                } else if (userFunctions.count(call->name)) {
                    sig = &userFunctions[call->name];
                }

                vector<EP> positionalArgs;
                map<int, EP> namedArgs;
                int nextPos = call->isMethodCall ? 1 : 0; // 成员函数第 0 个参数是 this

                while (!is(TK::RP) && !is(TK::END)) {
                    bool parsedNamed = false;
                    // 预判命名参数：foo(b=1)
                    if (sig && is(TK::ID) && tk(1).k == TK::ASSIGN) {
                        string paramName = tk().s;
                        int idx = -1;
                        for (int i = 0; i < (int)sig->params.size(); i++) {
                            if (sig->params[i].name == paramName) { idx = i + (call->isMethodCall ? 1 : 0); break; }
                        }
                        if (idx != -1) {
                            p += 2; // 吃掉 ID 和 =
                            EP val = parseAssign();
                            if (namedArgs.count(idx) || idx < nextPos) {
                                error("第 " + to_string(ln) + " 行: 命名参数 '" + paramName + "' 顺序错误或重复");
                            }
                            namedArgs[idx] = std::move(val);
                            nextPos = idx + 1;
                            parsedNamed = true;
                        }
                    }
                    
                    if (!parsedNamed) {
                        EP arg = parseAssign();
                        if (!namedArgs.empty()) {
                            error("第 " + to_string(ln) + " 行: 位置参数不能在命名参数之后");
                        }
                        positionalArgs.push_back(std::move(arg));
                        nextPos = positionalArgs.size() + (call->isMethodCall ? 1 : 0);
                    }
                    if (!eat(TK::COMMA)) break;
                }
                expect(TK::RP, ")");

                // 重组参数并填充默认值
                if (sig) {
                    int offset = call->isMethodCall ? 1 : 0;
                    if (positionalArgs.size() > sig->params.size()) {
                        error("第 " + to_string(ln) + " 行: 函数 '" + call->name + "' 参数过多");
                    }
                    
                    // 把命名参数和位置参数按顺序合并
                    vector<EP> finalArgs;
                    for (size_t i = 0; i < sig->params.size(); i++) {
                        int realIdx = i + offset;
                        if (i < positionalArgs.size()) {
                            if (namedArgs.count(realIdx)) error("参数重复赋值");
                            finalArgs.push_back(std::move(positionalArgs[i]));
                        } else if (namedArgs.count(realIdx)) {
                            finalArgs.push_back(std::move(namedArgs[realIdx]));
                        } else if (sig->params[i].defaultVal) {
                            finalArgs.push_back(cloneExpr(sig->params[i].defaultVal.get())); // 拷贝默认值
                        } else {
                            error("第 " + to_string(ln) + " 行: 函数/方法 '" + call->name + "' 缺少参数 '" + sig->params[i].name + "'");
                            finalArgs.push_back(make_unique<EIntLit>(0));
                        }
                    }
                    
                    // 把剩余参数拼回去 (针对成员函数，this 在索引 0)
                    for (auto& fa : finalArgs) {
                        call->args.push_back(std::move(fa));
                    }
                } else {
                    // 没有签名（内置函数），直接用位置参数
                    if (!namedArgs.empty()) error("不支持对内置函数使用命名参数");
                    for (auto& pa : positionalArgs) {
                        call->args.push_back(std::move(pa));
                    }
                }

                resolveCallType(call.get());
                checkCallArgs(call.get());
                e = move(call);
                continue; 
            }

            // 4. 处理成员访问 . 或 ->
            if (is(TK::DOT) || is(TK::ARROW)) {
                int ln = tk().line;
                bool isArrow = is(TK::ARROW);
                p++;
                string member = tk().s; p++;

                auto ma = make_unique<EMemberAccess>();
                ma->obj = move(e);
                ma->memberName = member;
                ma->isArrow = isArrow;
                ma->line = ln;
                
                if (ma->obj->ty.isStruct()) {
                    string sname = ma->obj->ty.structName;
                    auto it = records.find(sname);
                    if (it != records.end()) {
                        if (it->second.members.count(member)) {
                            ma->ty = it->second.members[member]->ty;
                        } else if (it->second.methods.count(member)) {
                            ma->ty.b = BT::INT; // 函数指针占位
                        } else {
                            error("第 " + to_string(ln) + " 行: 类 '" + sname + "' 没有成员 '" + member + "'");
                        }
                    }
                } else if (ma->obj->ty.ptr > 0 && ma->obj->ty.b == BT::STRUCT) {
                    // 如果是指针，允许 -> 访问，退化成普通结构体
                    Type t = ma->obj->ty; t.ptr--;
                    // 类似上面的查表逻辑，略...
                }
                e = move(ma);
                continue;
            }

            // 其它情况跳出循环
            break;
        }
        return e;
    }

    void resolveCallType(ECall* call) {
        // 1. 处理成员方法调用
        if (call->isMethodCall) {
            if (call->args.empty()) return;
            Type objTy = call->args[0]->ty;
            
            // 如果是指针，先解一层
            Type baseTy = objTy;
            if (baseTy.ptr > 0) baseTy.ptr--;
            
            if (baseTy.isStruct()) {
                string clsName = baseTy.structName;
                auto it = records.find(clsName);
                if (it != records.end()) {
                    // 处理析构函数特例
                    if (call->name == "dtor") {
                        call->ty.b = BT::VOID;
                        return;
                    }
                    auto mIt = it->second.methods.find(call->name);
                    if (mIt != it->second.methods.end()) {
                        call->ty = mIt->second.ret;
                        return;
                    }
                }
            }
            error("第 " + to_string(call->line) + " 行: 结构体/类中找不到方法 '" + call->name + "'");
            call->ty.b = BT::INT;
            return;
        }

        // 2. make_pair / make_tuple
        if (call->name == "make_pair") {
            Type pt; pt.b = BT::PAIR;
            if (call->args.size() >= 1) pt.args.push_back(call->args[0]->ty);
            else pt.args.push_back(Type{});
            if (call->args.size() >= 2) pt.args.push_back(call->args[1]->ty);
            else pt.args.push_back(Type{});
            call->ty = pt;
            return;
        }
        if (call->name == "make_tuple") {
            Type pt; pt.b = BT::TUPLE;
            for (auto& a : call->args) pt.args.push_back(a->ty);
            call->ty = pt;
            return;
        }

        // 3. 用户普通函数
        auto it = userFunctions.find(call->name);
        if (it != userFunctions.end()) { call->ty = it->second.ret; return; }

        // 4. 内置类型特殊处理
        auto bt = builtinFuncs.find(call->name);
        if (bt != builtinFuncs.end()) { call->ty = bt->second; return; }

        if (call->name == "swap" && call->args.size() == 2) {
            if (call->args[0]->ty != call->args[1]->ty)
                warn("第 " + to_string(call->line) + " 行: swap 参数类型不同，可能发生截断");
            call->ty.b = BT::VOID;
            return;
        }
        if ((call->name == "max" || call->name == "min") && call->args.size() >= 1) {
            if (call->args.size() == 2 && call->args[0]->ty != call->args[1]->ty)
                warn("第 " + to_string(call->line) + " 行: " + call->name + " 参数类型不同");
            call->ty = call->args[0]->ty;
            return;
        }
        if (call->name == "middle" && call->args.size() == 3) {
            call->ty = call->args[0]->ty;
            return;
        }
        if (call->name == "abs" && call->args.size() == 1) {
            call->ty = call->args[0]->ty; return;
        }
        if (call->name == "sqrt" && call->args.size() == 1) {
            call->ty.b = BT::DOUBLE; return;
        }
        if (call->name == "pow" && call->args.size() == 2) {
            if (call->args[0]->ty.isIntLike() && call->args[1]->ty.isIntLike()) {
                call->ty = call->args[0]->ty;
            } else call->ty.b = BT::DOUBLE;
            return;
        }
        if ((call->name == "floor" || call->name == "ceil") && call->args.size() == 1) {
            call->ty.b = BT::LL; return;
        }
        if ((call->name == "sort" || call->name == "reverse" || call->name == "fill")) {
            call->ty.b = BT::VOID; return;
        }
        if (call->name == "sum" && call->args.size() == 2) {
            call->ty = call->args[0]->ty; call->ty.ptr = 0; return;
        }
        if (call->name == "lower_bound" || call->name == "upper_bound" ||
            call->name == "max_element" || call->name == "min_element") {
            if (!call->args.empty()) call->ty = call->args[0]->ty;
            else call->ty.b = BT::INT;
            return;
        }
        if (call->name == "isupper" || call->name == "islower" || 
            call->name == "isalpha" || call->name == "isdigit" || call->name == "isprime") {
            call->ty.b = BT::BOOL; return;
        }
        if (call->name == "unique" && call->args.size() == 2) {
            call->ty = call->args[0]->ty; return;
        }
        if (call->name == "srand" && call->args.size() == 1) {
            call->ty.b = BT::VOID; return;
        }
        if (call->name == "rand" && call->args.size() == 0) {
            call->ty.b = BT::INT; return;
        }
        if (call->name == "shuffle" && (call->args.size() == 2 || call->args.size() == 3)) {
            call->ty.b = BT::VOID; return;
        }

        // 5. 库函数
        if (call->name == "printf" || call->name == "scanf" ||
            call->name == "putchar" || call->name == "getchar" ||
            call->name == "fflush") {
            call->ty.b = BT::INT; return;
        }
        
        // 6. 未声明
        error("第 " + to_string(call->line) + " 行: 调用了未声明的函数 '" + call->name + "'");
        call->ty.b = BT::INT;
    }

    EP parsePrimary() {
        if (is(TK::INT_LIT)) {
            auto e = make_unique<EIntLit>(tk().i); 
            e->uv = tk().ui;
            e->isUnsigned = tk().isUnsigned;
            if (e->isUnsigned) {
                e->ty.b = BT::LL;
                e->ty.isUnsigned = true;
            }
            e->line = tk().line; p++; return e;
        }
        if (is(TK::DBL_LIT)) { auto e = make_unique<EDblLit>(tk().d); e->line = tk().line; p++; return e; }
        if (is(TK::K_TRUE))  { auto e = make_unique<EBoolLit>(true);  e->line = tk().line; p++; return e; }
        if (is(TK::K_FALSE)) { auto e = make_unique<EBoolLit>(false); e->line = tk().line; p++; return e; }
        if (is(TK::STR_LIT)) {
            auto e = make_unique<EStrLit>(tk().s); e->line = tk().line; p++; return e;
        }
        // 强制全局变量 ::
        if (is(TK::COLONCOLON)) {
            int ln = tk().line; p++;
            if (!is(TK::ID)) { error("第 " + to_string(ln) + " 行: :: 后缺少标识符"); return nullptr; }
            string name = tk().s; p++;
            auto e = make_unique<EIdent>();
            e->name = name; e->line = ln;
            e->forceGlobal = true;

            Var* v = nullptr;
            if (!scopes.empty()) {
                auto it = scopes[0].find(name); // 只在全局作用域(scopes[0])找
                if (it != scopes[0].end()) v = it->second;
            }
            if (v) {
                e->var = v;
                e->ty = v->ty;
                if (!v->dims.empty()) e->ty.ptr += v->dims.size();
            } else {
                error("第 " + to_string(ln) + " 行: 强制全局作用域，但不存在全局变量或函数 '" + name + "'");
                e->ty.b = BT::INT;
            }
            return e;
        }

        // 强制标准库 std::
        if (is(TK::ID) && tk().s == "std" && tk(1).k == TK::COLONCOLON && tk(2).k == TK::ID) {
            int ln = tk().line;
            p += 2;
            string name = tk().s; p++;
            auto e = make_unique<EIdent>();
            e->name = name; e->line = ln;
            e->ty.b = BT::INT;
            return e;
        }
        if (is(TK::ID)) {
            string name = tk().s; int ln = tk().line; p++;
            auto e = make_unique<EIdent>();
            e->name = name; e->line = ln;
            Var* v = lookup(name);
            if (v) {
                e->var = v;
                e->ty = v->ty;
                // 如果变量是数组，需要让它退化为指针
                if (!v->dims.empty()) e->ty.ptr += v->dims.size(); 
            } else if (currentClass != "" && records[currentClass].members.count(name)) {
                // 隐式 this 访问
                e->isImplicitThis = true;
                e->ty = records[currentClass].members[name]->ty;
            } else if (tk().k == TK::LP) {
                // 后面紧跟 ( 的当作函数调用
                e->ty.b = BT::INT;
            } else if (name == "less" || name == "greater") {
                e->ty.b = BT::INT;   // 内置比较器
            } else if (userFunctions.count(name) || builtinFuncs.count(name) || 
                       name == "make_pair" || name == "make_tuple") {
                // 函数名作为表达式传递（例如作为比较器）
                e->ty.b = BT::INT;   // 在 C 后端中它会被原样输出，并传给宏或函数
            } else {
                error("第 " + to_string(ln) + " 行: 未声明的标识符 '" + name + "'");
                e->ty.b = BT::INT;
            }
            return e;
        }
        if (is(TK::LP)) {
            p++;
            EP e = parseExpr();
            expect(TK::RP, ")");
            return e;
        }
        if (is(TK::LB)) {
            // {a, b, c} 初始化列表
            int ln = tk().line; p++;
            auto il = make_unique<EInitList>();
            il->line = ln;
            while (!is(TK::RB) && !is(TK::END)) {
                il->items.push_back(parseAssign());
                if (!eat(TK::COMMA)) break;
            }
            expect(TK::RB, "}");
            return il;
        }
        error("第 " + to_string(tk().line) + " 行: 无法解析表达式，遇到 " + tkDesc(tk()));
        auto e = make_unique<EIntLit>(0);
        if (!is(TK::END)) p++;
        return e;
    }

    // ==========================================================
    //  语句解析
    // ==========================================================
    SP parseStmt() {
        if (is(TK::LB)) return parseBlock();
        if (is(TK::K_IF)) return parseIf();
        if (is(TK::K_WHILE)) return parseWhile();
        if (is(TK::K_DO)) return parseDoWhile();
        if (is(TK::K_FOR)) return parseFor();
        if (is(TK::K_RETURN)) {
            int ln = tk().line; p++;
            
            EP retExpr;
            if (!is(TK::SEMI)) retExpr = parseExpr();
            expect(TK::SEMI, ";");
            
            // 检查当前作用域内是否有需要析构的对象
            bool hasObjs = false;
            for (auto& objs : scopeObjects) {
                if (!objs.empty()) { hasObjs = true; break; }
            }
            
            if (!hasObjs) {
                auto s = make_unique<SReturn>();
                s->line = ln;
                s->e = move(retExpr);
                return s;
            }
            
            // 如果有对象需要析构，必须先保存返回值，然后析构，最后 return
            auto retBlock = make_unique<SBlock>();
            retBlock->line = ln;
            
            string tempVar = "";
            Type retTy;
            if (retExpr) {
                retTy = retExpr->ty;
                tempVar = "__ret_" + to_string(++tempId);
                auto decl = make_unique<SDecl>();
                decl->line = ln;
                Var* v = newVar(tempVar, retTy, {}, false);
                SDecl::Item item; item.v = v; item.init = move(retExpr);
                decl->items.push_back(move(item));
                retBlock->body.push_back(move(decl));
            }
            
            // 倒序析构所有活跃作用域里的对象
            for (int i = (int)scopeObjects.size() - 1; i >= 0; i--) {
                for (int j = (int)scopeObjects[i].size() - 1; j >= 0; j--) {
                    auto d = make_unique<SExpr>();
                    auto c = make_unique<ECall>();
                    c->name = "dtor";
                    c->isMethodCall = true;
                    c->line = ln;
                    
                    auto id = make_unique<EIdent>();
                    id->name = scopeObjects[i][j]->name;
                    id->var = scopeObjects[i][j];
                    id->ty = scopeObjects[i][j]->ty;
                    
                    c->args.push_back(move(id));
                    d->e = move(c);
                    retBlock->body.push_back(move(d));
                }
            }
            
            auto retStmt = make_unique<SReturn>();
            retStmt->line = ln;
            if (!tempVar.empty()) {
                auto id = make_unique<EIdent>();
                id->name = tempVar;
                id->ty = retTy;
                retStmt->e = move(id);
            }
            
            retBlock->body.push_back(move(retStmt));
            return retBlock;
        }
        if (is(TK::K_BREAK))    { p++; expect(TK::SEMI, ";"); return make_unique<SBreak>(); }
        if (is(TK::K_CONTINUE)) { p++; expect(TK::SEMI, ";"); return make_unique<SContinue>(); }
        if (is(TK::SEMI))       { p++; return make_unique<SBlock>(); }
        if (isTypeStart())      return parseDecl();
        if (is(TK::ID) && tk().s == "cout") { p++; return parseCout(false); }
        if (is(TK::ID) && tk().s == "cin")  { p++; return parseCin(); }
        if (is(TK::ID) && tk().s == "cerr") { p++; return parseCout(true); }
        if (is(TK::ID) && tk().s == "std" && tk(1).k == TK::COLONCOLON && tk(2).k == TK::ID) {
            string n = tk(2).s;
            if (n == "cout") { p += 3; return parseCout(false); }
            if (n == "cerr") { p += 3; return parseCout(true); }
            if (n == "cin")  { p += 3; return parseCin(); }
        }

        auto s = make_unique<SExpr>();
        s->line = tk().line;
        s->e = parseExpr();
        expect(TK::SEMI, ";");
        return s;
    }

    SP parseBlock() {
        expect(TK::LB, "{");
        scopes.push_back({});
        scopeObjects.push_back({}); // 开启对象追踪
        
        auto blk = make_unique<SBlock>();
        while (!is(TK::RB) && !is(TK::END)) blk->body.push_back(parseStmt());
        expect(TK::RB, "}");
        
        // 生成逆序析构
        for (int i = (int)scopeObjects.back().size() - 1; i >= 0; i--) {
            auto d = make_unique<SExpr>();
            auto c = make_unique<ECall>();
            c->name = "dtor";        // 永远只叫 dtor
            c->isMethodCall = true;
            c->line = blk->line;
            
            auto id = make_unique<EIdent>(); 
            id->name = scopeObjects.back()[i]->name; 
            id->var = scopeObjects.back()[i];
            id->ty = scopeObjects.back()[i]->ty; // 这一步极其重要，必须赋对类型
            
            c->args.push_back(move(id)); // 直接传变量，不要 &，genCallC 里会自动补
            d->e = move(c);
            blk->body.push_back(move(d));
        }
        
        scopeObjects.pop_back();
        scopes.pop_back();
        return blk;
    }

    SP parseIf() {
        int ln = tk().line; p++;
        expect(TK::LP, "(");
        auto s = make_unique<SIf>();
        s->line = ln;
        s->cond = parseExpr();
        expect(TK::RP, ")");
        s->thenS = parseStmt();
        if (eat(TK::K_ELSE)) s->elseS = parseStmt();

        // -O2 优化：常量化简
        if (optLevel >= 2) {
            long long cv;
            if (evalConstBool(s->cond.get(), cv)) {
                // 条件能在编译期算出确定的值
                auto blk = make_unique<SBlock>();
                blk->line = ln;
                
                if (cv != 0) {
                    // 只保留 then 分支
                    if (s->thenS) blk->body.push_back(std::move(s->thenS));
                } else {
                    // 只保留 else 分支
                    if (s->elseS) blk->body.push_back(std::move(s->elseS));
                }
                return blk; // 丢弃掉原来的 SIf 结构，直接用块替换
            }
        }
        // 不是常量，或者没有开优化，原样返回
        return s;
    }
    SP parseWhile() {
        int ln = tk().line; p++;
        expect(TK::LP, "(");
        auto s = make_unique<SWhile>();
        s->line = ln;
        s->cond = parseExpr();
        expect(TK::RP, ")");
        s->body = parseStmt();

        // -O2 优化：常量化简
        if (optLevel >= 2) {
            long long cv;
            if (evalConstBool(s->cond.get(), cv) && cv == 0) {
                auto empty = make_unique<SBlock>();
                empty->line = ln;
                return empty; // while(false) 直接剔除
            }
        }
        return s;
    }
    SP parseDoWhile() {
        int ln = tk().line; p++;
        auto s = make_unique<SDoWhile>();
        s->line = ln;
        s->body = parseStmt();
        if (!eat(TK::K_WHILE)) error("第 " + to_string(tk().line) + " 行: do 后缺少 while");
        expect(TK::LP, "(");
        s->cond = parseExpr();
        expect(TK::RP, ")");
        expect(TK::SEMI, ";");

        // -O2 优化：常量化简
        if (optLevel >= 2) {
            long long cv;
            if (evalConstBool(s->cond.get(), cv) && cv == 0) {
                // 等价于直接执行一次 { ... }
                return std::move(s->body);
            }
        }
        return s;
    }
    static bool exprRefersTo(Expr* e, const string& name) {
        if (!e) return false;
        if (auto x = dynamic_cast<EIdent*>(e)) return x->name == name;
        if (auto x = dynamic_cast<EBinOp*>(e))
            return exprRefersTo(x->l.get(), name) || exprRefersTo(x->r.get(), name);
        if (auto x = dynamic_cast<EUnOp*>(e)) return exprRefersTo(x->e.get(), name);
        if (auto x = dynamic_cast<EAssign*>(e))
            return exprRefersTo(x->l.get(), name) || exprRefersTo(x->r.get(), name);
        if (auto x = dynamic_cast<EIndex*>(e))
            return exprRefersTo(x->b.get(), name) || exprRefersTo(x->i.get(), name);
        if (auto x = dynamic_cast<ECast*>(e)) return exprRefersTo(x->e.get(), name);
        if (auto x = dynamic_cast<EPostOp*>(e)) return exprRefersTo(x->e.get(), name);
        if (auto x = dynamic_cast<EMemberAccess*>(e)) return exprRefersTo(x->obj.get(), name);
        if (auto x = dynamic_cast<EInitList*>(e)) {
            for (auto& a : x->items) if (exprRefersTo(a.get(), name)) return true;
        }
        if (auto x = dynamic_cast<ECall*>(e)) {
            for (auto& a : x->args) if (exprRefersTo(a.get(), name)) return true;
        }
        return false;
    }

    // -O2：for (int i=L; i<=R; i++) a += b;  =>  a += b*(R-L+1);
    SP tryFoldSimpleLoop(SFor* s, int ln) {
        if (!s->init || !s->cond || !s->step || !s->body) return nullptr;
        auto decl = dynamic_cast<SDecl*>(s->init.get());
        if (!decl || decl->items.size() != 1) return nullptr;
        auto& item = decl->items[0];
        if (!item.init || !item.v || !item.v->dims.empty()) return nullptr;
        auto startLit = dynamic_cast<EIntLit*>(item.init.get());
        if (!startLit) return nullptr;
        string iv = item.v->name;
        long long start = startLit->v;

        auto cond = dynamic_cast<EBinOp*>(s->cond.get());
        if (!cond) return nullptr;
        EIdent* cid = nullptr; EIntLit* clit = nullptr; bool ivOnLeft = false;
        if (dynamic_cast<EIdent*>(cond->l.get()) && dynamic_cast<EIntLit*>(cond->r.get())) {
            cid = dynamic_cast<EIdent*>(cond->l.get());
            clit = dynamic_cast<EIntLit*>(cond->r.get());
            ivOnLeft = true;
        } else if (dynamic_cast<EIdent*>(cond->r.get()) && dynamic_cast<EIntLit*>(cond->l.get())) {
            cid = dynamic_cast<EIdent*>(cond->r.get());
            clit = dynamic_cast<EIntLit*>(cond->l.get());
            ivOnLeft = false;
        }
        if (!cid || cid->name != iv || !clit) return nullptr;

        bool upward = false, downward = false;
        if (auto po = dynamic_cast<EPostOp*>(s->step.get())) {
            if (auto id = dynamic_cast<EIdent*>(po->e.get())) {
                if (id->name == iv) {
                    if (po->op == "++") upward = true;
                    else if (po->op == "--") downward = true;
                }
            }
        }
        else if (auto u = dynamic_cast<EUnOp*>(s->step.get())) {
            if (u->e) {
                if (auto id = dynamic_cast<EIdent*>(u->e.get())) {
                    if (id->name == iv) {
                        if (u->op == "++") upward = true;
                        else if (u->op == "--") downward = true;
                    }
                }
            }
        } else if (auto as = dynamic_cast<EAssign*>(s->step.get())) {
            if ((as->op == "+=" || as->op == "-=") && as->l && as->r) {
                if (auto id = dynamic_cast<EIdent*>(as->l.get())) {
                    if (id->name == iv) {
                        if (auto one = dynamic_cast<EIntLit*>(as->r.get())) {
                            if (as->op == "+=" && one->v == 1) upward = true;
                            if (as->op == "-=" && one->v == 1) downward = true;
                        }
                    }
                }
            }
        }
        if (!upward && !downward) return nullptr;

        long long end = clit->v;
        long long count = 0;
        string op = cond->op;
        if (!ivOnLeft) {
            if (op == ">") op = "<";
            else if (op == ">=") op = "<=";
            else if (op == "<") op = ">";
            else if (op == "<=") op = ">=";
        }
        if      (upward   && op == "<")  count = end - start;
        else if (upward   && op == "<=") count = end - start + 1;
        else if (downward && op == ">")  count = start - end;
        else if (downward && op == ">=") count = start - end + 1;
        else return nullptr;
        if (count < 0) count = 0;

        Stmt* body = s->body.get();
        if (auto blk = dynamic_cast<SBlock*>(body)) {
            if (blk->body.size() != 1) return nullptr;
            body = blk->body[0].get();
        }
        auto es = dynamic_cast<SExpr*>(body);
        if (!es) return nullptr;
        auto as = dynamic_cast<EAssign*>(es->e.get());
        if (!as) return nullptr;
        if (as->op != "+=" && as->op != "-=") return nullptr;
        if (exprRefersTo(as->l.get(), iv) || exprRefersTo(as->r.get(), iv)) return nullptr;
        if (hasSideEffect(as->l.get()) || hasSideEffect(as->r.get())) return nullptr;

        auto blk = make_unique<SBlock>();
        blk->line = ln;
        if (count == 0) return blk;
        if (count == 1) {
            auto one = make_unique<SExpr>();
            one->line = ln;
            one->e = std::move(es->e);
            blk->body.push_back(std::move(one));
            return blk;
        }
        auto mul = make_unique<EBinOp>();
        mul->op = "*"; mul->line = ln;
        mul->l = std::move(as->r);
        mul->r = make_unique<EIntLit>(count);
        mul->ty = mul->l->ty;
        auto folded = make_unique<EAssign>();
        folded->op = as->op; folded->line = ln;
        folded->l = std::move(as->l);
        folded->r = std::move(mul);
        folded->ty = folded->l->ty;
        auto st = make_unique<SExpr>();
        st->line = ln;
        st->e = std::move(folded);
        blk->body.push_back(std::move(st));
        return blk;
    }

    SP parseFor() {
        int ln = tk().line; p++;
        expect(TK::LP, "(");
        auto s = make_unique<SFor>();
        s->line = ln;
        scopes.push_back({});
        scopeObjects.push_back({});
        if (is(TK::SEMI)) { p++; }
        else if (isTypeStart()) { s->init = parseDecl(); }
        else {
            auto st = make_unique<SExpr>();
            st->e = parseExpr();
            expect(TK::SEMI, ";");
            s->init = move(st);
        }
        if (!is(TK::SEMI)) s->cond = parseExpr();
        expect(TK::SEMI, ";");
        if (!is(TK::RP)) s->step = parseExpr();
        expect(TK::RP, ")");
        s->body = parseStmt();
        scopeObjects.pop_back();
        scopes.pop_back();

        // -O2：常量假条件直接删除循环
        if (optLevel >= 2 && s->cond) {
            long long cv;
            if (evalConstBool(s->cond.get(), cv) && cv == 0) {
                auto blk = make_unique<SBlock>();
                blk->line = ln;
                if (s->init) blk->body.push_back(std::move(s->init));
                return blk;
            }
        }
        // -O2：简单计数循环的累加折叠
        if (optLevel >= 2) {
            if (auto folded = tryFoldSimpleLoop(s.get(), ln)) return folded;
        }
        return s;
    }

    SP parseDecl() {
        auto s = make_unique<SDecl>();
        s->line = tk().line;
        Type base;
        tryParseType(base, false);  
        while (true) {
            Type varType = base;    
            while (is(TK::STAR)) { p++; varType.ptr++; } 

            string name = tk().s;
            int ln = tk().line;
            if (!eat(TK::ID)) { error("第 " + to_string(ln) + " 行: 变量声明缺少名字"); break; }
            if (scopes.empty()) scopes.push_back({});
            if (scopes.back().count(name)) error("第 " + to_string(ln) + " 行: 重复定义 '" + name + "'");

            vector<int> dims;
            while (is(TK::LSB)) {
                p++;
                int d = 0;
                if (is(TK::INT_LIT)) { d = (int)tk().i; p++; }
                dims.push_back(d);
                expect(TK::RSB, "]");
            }

            Var* v = newVar(name, varType, dims, false);
            scopes.back()[name] = v;

            // 确保 scopeObjects 有元素
            if (varType.isStruct()) {
                if (scopeObjects.empty()) scopeObjects.push_back({}); 
                scopeObjects.back().push_back(v); 
            }

            SDecl::Item item; item.v = v;
            if (eat(TK::ASSIGN)) {
                if (!dims.empty() && is(TK::LB)) {
                    p++;
                    item.hasList = true;
                    while (!is(TK::RB) && !is(TK::END)) {
                        item.initList.push_back(parseAssign());
                        if (!eat(TK::COMMA)) break;
                    }
                    expect(TK::RB, "}");
                } else {
                    item.init = parseAssign();
                    // 检查 void 赋值
                    if (item.init->ty.isVoid()) {
                        error("第 " + to_string(ln) + " 行: 不能将 void 类型的返回值赋给变量 '" + name + "'");
                    }
                }
            } 
            // 支持括号构造
            else if (varType.isStruct() && is(TK::LP)) {
                p++;
                auto call = make_unique<ECall>();
                call->name = varType.structName + "_ctor";
                call->ty = varType;
                while (!is(TK::RP) && !is(TK::END)) {
                    call->args.push_back(parseAssign());
                    if (!eat(TK::COMMA)) break;
                }
                expect(TK::RP, ")");
                item.init = move(call);
            }
            else if (!dims.empty() && is(TK::LB)) {
                p++;
                item.hasList = true;
                while (!is(TK::RB) && !is(TK::END)) {
                    item.initList.push_back(parseAssign());
                    if (!eat(TK::COMMA)) break;
                }
                expect(TK::RB, "}");
            }
            s->items.push_back(move(item));

            if (!eat(TK::COMMA)) break;
        }
        expect(TK::SEMI, ";");
        return s;
    }

    SP parseCout(bool isCerr) {
        int ln = tk().line;
        auto s = make_unique<SCout>();
        s->line = ln;
        s->isCerr = isCerr; // 赋值

        while (is(TK::SHL)) {
            p++;
            SOutItem it;
            bool isSpecial = false;
            
            // 允许 endl/flush 以及 std::endl/std::flush
            if (is(TK::ID) && tk().s == "endl") { p++; it.special = "endl"; isSpecial = true; }
            else if (is(TK::ID) && tk().s == "flush") { p++; it.special = "flush"; isSpecial = true; }
            else if (is(TK::ID) && tk().s == "std" && tk(1).k == TK::COLONCOLON && tk(2).k == TK::ID) {
                string n = tk(2).s;
                if (n == "endl") { p += 3; it.special = "endl"; isSpecial = true; }
                else if (n == "flush") { p += 3; it.special = "flush"; isSpecial = true; }
            }
            if (!isSpecial) it.e = parseAdd();
            s->items.push_back(move(it));
        }
        expect(TK::SEMI, ";");
        return s;
    }
    SP parseCin() {
        int ln = tk().line;
        auto s = make_unique<SCin>();
        s->line = ln;
        while (is(TK::SHR)) {
            p++;
            s->items.push_back(parseAdd());
        }
        expect(TK::SEMI, ";");
        return s;
    }

    // ==========================================================
    //  顶层
    // ==========================================================
    void parseProgram() {
        initBuiltins();
        scopes.push_back({});
        while (!is(TK::END)) {
            if (!parseTopLevel()) break;
        }
        scopes.pop_back();
    }

    void initBuiltins() {
        Type ii; ii.b = BT::INT;
        builtinFuncs["printf"] = ii;
        builtinFuncs["scanf"] = ii;
        builtinFuncs["putchar"] = ii;
        builtinFuncs["getchar"] = ii;
        builtinFuncs["fflush"] = ii;
    }

    bool parseTopLevel() {
        if (is(TK::END)) return false;
        if (is(TK::SEMI)) { p++; return true; }

        // 拦截 struct 和 class 定义
        if (is(TK::K_STRUCT) || is(TK::K_CLASS)) {
            parseStructDef();
            return true;
        }

        bool forceInline = false;
        while (is(TK::K_INLINE)) { p++; forceInline = true; }

        Type t;
        if (!tryParseType(t, false)) {
            error("第 " + to_string(tk().line) + " 行: 顶层期望类型，但遇到 " + tkDesc(tk()));
            return false;
        }
        while (is(TK::STAR)) { p++; t.ptr++; } // 手动略去返回类型的 *

        if (!is(TK::ID)) {
            error("第 " + to_string(tk().line) + " 行: 顶层期望标识符");
            return false;
        }
        string name = tk().s;
        int nameLine = tk().line;
        p++;

        if (is(TK::LP)) {
            if (name == "main") {
                if (t.b != BT::INT || t.ptr != 0 || t.isUnsigned)
                    error("第 " + to_string(nameLine) + " 行: main 函数必须返回 int");
                parseMainBody();
            } else {
                parseUserFunc(t, name, forceInline);
            }
        } else {
            // 解析全局变量
            parseGlobalVar(t, name);
        }
        return true;
    }

    void parseStructDef() {
        p++; // 吃掉 struct / class
        string name = tk().s; p++;
        
        RecordDef rec;
        rec.name = name;
        records[name] = rec; // 先占位，支持类内自引用
        
        expect(TK::LB, "{");
        string savedClass = currentClass;
        currentClass = name;

        while (!is(TK::RB) && !is(TK::END)) {
            bool mInline = false;
            while (is(TK::K_INLINE)) { p++; mInline = true; }
            // 忽略访问修饰符
            if (is(TK::ID) && (tk().s == "public" || tk().s == "private" || tk().s == "protected")) {
                p++;
                if (is(TK::COLON)) p++;
                continue;
            }
            
            // 解析析构函数
            if (is(TK::TILDE)) {
                p++;
                string dname = tk().s; p++;
                Type voidTy;
				voidTy.b = BT::VOID;
				parseMethodDef(name, true, name, voidTy, mInline);
                continue;
            }

            // 解析构造函数或普通成员
            if (is(TK::ID) && tk().s == name && tk(1).k == TK::LP) {
                // 构造函数
                p++;
                Type retTy; retTy.b = BT::VOID;
                parseMethodDef(name, false, name, retTy, mInline);
                continue;
            }

            // 解析普通方法或成员变量
            Type ty;
            if (tryParseType(ty)) {
                string mName = tk().s; p++;
                if (is(TK::LP)) {
                    // 成员函数
                    parseMethodDef(name, false, mName, ty, mInline);
                } else {
                    // 成员变量
                    while (true) {
                        Var* v = newVar(mName, ty, {}, false);
                        rec.members[mName] = v;
                        records[name].members[mName] = v;
                        if (!eat(TK::COMMA)) break;
                        mName = tk().s; p++;
                    }
                    expect(TK::SEMI, ";");
                }
            } else {
                p++; // 容错
            }
        }
        expect(TK::RB, "}");
        eat(TK::SEMI); // 忽略结尾的 ;
        currentClass = savedClass;

        // 生成 C 的 struct 定义
        typedefs << "typedef struct " << name << " {\n";
        for (auto& kv : records[name].members) {
            typedefs << "    " << ctypeName(kv.second->ty) << " " << kv.first << ";\n";
        }
        if (records[name].members.empty()) typedefs << "    char _empty;\n";
        typedefs << "} " << name << ";\n\n";
    }
    void parseMethodDef(const string& clsName, bool isDtor, const string& funcName, Type ret, bool forceInline = false) {
        expect(TK::LP, "(");
        scopes.push_back({});
        scopeObjects.push_back({});

        // 隐式插入 this 参数
        Type thisTy; thisTy.b = BT::STRUCT; thisTy.structName = clsName; thisTy.ptr = 1;
        Var* thisVar = newVar("this", thisTy, {}, false);
        scopes.back()["this"] = thisVar;

        vector<ParamDef> params;
        while (!is(TK::RP) && !is(TK::END)) {
            Type pt;
            tryParseType(pt);
            string pn = tk().s; p++;
            ParamDef pd; pd.ty = pt; pd.name = pn;
            if (eat(TK::ASSIGN)) {
                pd.defaultVal = std::move(parseAssign());
            }
            params.push_back(std::move(pd)); // 必须用 std::move
            
            scopes.back()[pn] = newVar(pn, pt, {}, false);
            if (!eat(TK::COMMA)) break;
        }
        expect(TK::RP, ")");

        // 注册方法签名
        FunctionSig sig;
        sig.ret = ret;
        sig.params = cloneParams(params); // 使用深拷贝
        records[clsName].methods[funcName] = std::move(sig);

        auto blk = parseStmt();
        scopeObjects.pop_back();
        scopes.pop_back();

        // 生成对应的 C 函数
        string cFuncName = clsName + "_" + (isDtor ? "dtor" : (funcName == clsName ? "ctor" : funcName));
        if (!isDtor && funcName == clsName) cFuncName = clsName + "_ctor";

        // 暂存到 stringstream，然后存入 map
        ostringstream complete;
        if (forceInline) complete << "inline __attribute__((always_inline)) ";
        complete << ctypeName(ret) << " " << cFuncName << "(" << clsName << "* this";
        for (size_t i = 0; i < params.size(); i++) {
            if (i) complete << ", ";
            complete << ctypeName(params[i].ty) << " " << params[i].name;
        }
        complete << ") {\n";

        ostringstream funcBuf;
        auto saved = cw; 
        cw = &funcBuf;
        if (optLevel >= 2) constVars.clear();
        genStmtC(blk.get());
        cw = saved;
        
        complete << funcBuf.str() << "}\n";
        
        // 存进 map，供最终输出
        methodFuncs.insert(cFuncName); // 记录类方法
        funcCodeMap[cFuncName] = complete.str();
    }

    void parseUserFunc(Type ret, const string& name, bool forceInline = false) {
        expect(TK::LP, "(");
        scopes.push_back({});
        scopeObjects.push_back({});
        vector<ParamDef> params;
        while (!is(TK::RP) && !is(TK::END)) {
            Type pt;
            if (!tryParseType(pt)) { 
                error("第 " + to_string(tk().line) + " 行: 函数 '" + name + "' 参数类型缺失"); 
                // 容错：跳过直到遇到 , 或 )
                while (!is(TK::COMMA) && !is(TK::RP) && !is(TK::END)) p++;
                if (is(TK::COMMA)) { p++; continue; }
                else break;
            }
            if (!is(TK::ID)) { 
                error("第 " + to_string(tk().line) + " 行: 函数 '" + name + "' 参数名缺失"); 
                while (!is(TK::COMMA) && !is(TK::RP) && !is(TK::END)) p++;
                if (is(TK::COMMA)) { p++; continue; }
                else break;
            }
            string pn = tk().s; p++;

            ParamDef pd; pd.ty = pt; pd.name = pn;
            if (eat(TK::ASSIGN)) {
                pd.defaultVal = std::move(parseAssign());
            }
            params.push_back(std::move(pd)); // 必须用 std::move
            
            Var* v = newVar(pn, pt, {}, false);
            scopes.back()[pn] = v;
            if (!eat(TK::COMMA)) break;
        }
        expect(TK::RP, ")");

        FunctionSig sig;
        sig.ret = ret;
        sig.params = cloneParams(params);
        userFunctions[name] = std::move(sig); // 先注册

        if (!is(TK::LB)) {
            error("第 " + to_string(tk().line) + " 行: 函数 '" + name + "' 缺少函数体 {");
            scopes.pop_back();
            return;
        }
        auto blk = parseStmt();
        scopeObjects.pop_back();
        scopes.pop_back();

        ostringstream funcBuf;
        auto saved = cw; 
        cw = &funcBuf;
        if (optLevel >= 2) constVars.clear();
        genStmtC(blk.get());
        cw = saved;

        ostringstream complete;
        if (forceInline) complete << "inline __attribute__((always_inline)) ";
        else if (optLevel >= 2) complete << "inline ";
        complete << ctypeName(ret) << " " << name << "(";
        if (params.empty()) complete << "void";
        else for (size_t i = 0; i < params.size(); i++) {
            if (i) complete << ", ";
            complete << ctypeName(params[i].ty) << " " << params[i].name;
        }
        complete << ") {\n" << funcBuf.str() << "}\n";
        
        funcCodeMap[name] = complete.str(); // 存进 map
    }

    void parseGlobalVar(Type base, const string& firstName) {
        string name = firstName;
        while (true) {
            vector<int> dims;
            while (is(TK::LSB)) {
                p++;
                int d = 0;
                if (is(TK::INT_LIT)) { d = (int)tk().i; p++; }
                dims.push_back(d);
                expect(TK::RSB, "]");
            }
            Var* v = newVar(name, base, dims, true);

            EP initExpr;
            vector<EP> initList;
            bool hasList = false;
            if (eat(TK::ASSIGN)) {
                if (is(TK::LB)) {
                    p++;
                    hasList = true;
                    while (!is(TK::RB) && !is(TK::END)) {
                        initList.push_back(parseAssign());
                        if (!eat(TK::COMMA)) break;
                    }
                    expect(TK::RB, "}");
                } else {
                    initExpr = parseAssign();
                }
            }

            string baseStr = ctypeName(base);
            ccode << baseStr << " g_" << name; 
            for (int d : dims) {
                if (d > 0) ccode << "[" << d << "]";
                else ccode << "[]";
            }
            if (hasList) {
                ccode << " = {";
                for (size_t i = 0; i < initList.size(); i++) {
                    if (i) ccode << ", ";
                    ccode << genExprC(initList[i].get());
                }
                ccode << "}";
            } else if (initExpr) {
                ccode << " = " << genExprC(initExpr.get());
            } else if (!dims.empty()) {
                // 数组不初始化
            } else {
                // 标量：默认零初始化
                ccode << " = 0";
            }
            ccode << ";\n";

            if (scopes.empty()) scopes.push_back({});
            scopes.back()[name] = v;

            if (!eat(TK::COMMA)) break;
            while (is(TK::STAR)) { p++; } // 跳过后续全局变量的 *
            if (!is(TK::ID)) { error("第 " + to_string(tk().line) + " 行: 全局变量声明错误"); break; }
            name = tk().s;
            p++;
        }
        expect(TK::SEMI, ";");
    }

    void parseMainBody() {
        expect(TK::LP, "(");
        expect(TK::RP, ")");
        scopes.push_back({});
        scopeObjects.push_back({});

        expect(TK::LB, "{");
        auto blk = make_unique<SBlock>();
        while (!is(TK::RB) && !is(TK::END)) blk->body.push_back(parseStmt());
        expect(TK::RB, "}");
        
        // main 函数结束时的析构注入（与 parseBlock 保持完全一致）
        for (int i = (int)scopeObjects.back().size() - 1; i >= 0; i--) {
            auto d = make_unique<SExpr>();
            auto c = make_unique<ECall>();
            c->name = "dtor"; // 永远只叫 dtor，让 genCallC 去拼类名
            c->isMethodCall = true;
            c->line = blk->line;
            
            auto id = make_unique<EIdent>(); 
            id->name = scopeObjects.back()[i]->name; 
            id->var = scopeObjects.back()[i];
            id->ty = scopeObjects.back()[i]->ty;
            
            c->args.push_back(move(id)); // 直接传变量，不要 & 和 EUnOp
            d->e = move(c);
            blk->body.push_back(move(d));
        }

        scopeObjects.pop_back();
        scopes.pop_back();

        if (optLevel >= 2) constVars.clear();
        cfunc << "int main() {\n";
        auto saved = cw;
        cw = &cfunc;
        for (auto& st : blk->body) genStmtC(st.get());
        cw = saved;
        cfunc << "    return 0;\n}\n";
    }

    // ==========================================================
    //  C 代码生成
    // ==========================================================
    bool hasBreakOrContinue(Stmt* s) {
        if (!s) return false;
        if (dynamic_cast<SBreak*>(s) || dynamic_cast<SContinue*>(s)) return true;
        if (auto b = dynamic_cast<SBlock*>(s)) {
            for (auto& st : b->body) if (hasBreakOrContinue(st.get())) return true;
        }
        if (auto i = dynamic_cast<SIf*>(s)) {
            return hasBreakOrContinue(i->thenS.get()) || hasBreakOrContinue(i->elseS.get());
        }
        if (auto w = dynamic_cast<SWhile*>(s)) return hasBreakOrContinue(w->body.get());
        if (auto d = dynamic_cast<SDoWhile*>(s)) return hasBreakOrContinue(d->body.get());
        if (auto f = dynamic_cast<SFor*>(s)) return hasBreakOrContinue(f->body.get());
        return false;
    }
    bool hasSideEffect(Expr* e) {
        if (!e) return false;
        if (dynamic_cast<EAssign*>(e) || dynamic_cast<EPostOp*>(e)) return true;
        if (auto x = dynamic_cast<EUnOp*>(e)) {
            if (x->op == "++" || x->op == "--") return true;
            return hasSideEffect(x->e.get());
        }
        if (auto x = dynamic_cast<ECall*>(e)) {
            // make_pair/make_tuple 无副作用
            if (x->name == "make_pair" || x->name == "make_tuple")
                return false;
            return true;
        }
        if (auto x = dynamic_cast<EBinOp*>(e))
            return hasSideEffect(x->l.get()) || hasSideEffect(x->r.get());
        return false;
    }

    string genInitListAs(const Type& target, EInitList* il) {
        string st = ctypeName(target);
        string r = "(" + st + "){";
        for (size_t i = 0; i < il->items.size(); i++) {
            if (i) r += ", ";
            r += genExprC(il->items[i].get());
        }
        r += "}";
        return r;
    }

    string genLValueC(Expr* e) {
        bool old = inLValue;
        inLValue = true;
        string r = genExprC(e);
        inLValue = old;
        return r;
    }

    string genExprC(Expr* e) {
        if (!e) return "0";
        if (optLevel >= 2 && !inLValue) {
            CVal cv;
            if (evalConstVal(e, cv) && cv.k != CVal::ADDR) {
                string lit = genConstC(cv);
                if (!lit.empty()) return lit;
            }
        }

        if (auto x = dynamic_cast<EIntLit*>(e)) {
            if (x->isUnsigned) return to_string(x->uv) + "ULL";
            if (x->v > INT_MAX || x->v < INT_MIN) return to_string(x->v) + "LL";
            return to_string(x->v);
        }
        if (auto x = dynamic_cast<EDblLit*>(e)) {
            ostringstream ss; ss << setprecision(17) << x->v;
            string s = ss.str();
            if (s.find('.') == string::npos && s.find('e') == string::npos
                && s.find('E') == string::npos) s += ".0";
            return s;
        }
        if (auto x = dynamic_cast<EBoolLit*>(e)) return x->v ? "1" : "0";
        if (auto x = dynamic_cast<EStrLit*>(e)) return "\"" + escapeCString(x->s) + "\"";
        if (auto x = dynamic_cast<EIdent*>(e)) {
            if (x->name == "less" || x->name == "greater") return x->name;
            if (x->isImplicitThis) return "(this->" + x->name + ")";
            if (x->var && x->var->isGlobal) return "g_" + x->name;
            return x->name;
        }
        // 生成成员访问
        if (auto x = dynamic_cast<EMemberAccess*>(e)) {
            string op = x->isArrow ? "->" : ".";
            return "(" + genExprC(x->obj.get()) + op + x->memberName + ")";
        }
        if (auto x = dynamic_cast<EInitList*>(e)) {
            // 未知目标类型，按 int 数组
            string r = "{";
            for (size_t i = 0; i < x->items.size(); i++) {
                if (i) r += ", ";
                r += genExprC(x->items[i].get());
            }
            r += "}";
            return r;
        }
        if (auto x = dynamic_cast<EBinOp*>(e)) {
            string L = genExprC(x->l.get());
            string R = genExprC(x->r.get());
            
            // -O1 优化：常量折叠
            if (optLevel >= 1) {
                if (auto li = dynamic_cast<EIntLit*>(x->l.get())) {
                    if (auto ri = dynamic_cast<EIntLit*>(x->r.get())) {
                        long long v1 = li->v, v2 = ri->v, res = 0;
                        bool folded = true;
                        if (x->op == "+") res = v1 + v2;
                        else if (x->op == "-") res = v1 - v2;
                        else if (x->op == "*") res = v1 * v2;
                        else if (x->op == "/" && v2 != 0) res = v1 / v2;
                        else if (x->op == "%" && v2 != 0) res = v1 % v2;
                        else if (x->op == "<<") res = v1 << v2;
                        else if (x->op == ">>") res = v1 >> v2;
                        else folded = false;
                        
                        if (folded) return to_string(res);
                    }
                }
            }
            
            // -O1 优化：强度削弱 
            if (optLevel >= 1 && !hasSideEffect(x->l.get()) && x->ty.isIntLike()) {
                if (x->op == "*") {
                    auto applyStrength = [&](Expr* mul, Expr* litExpr) -> string {
                        if (auto lit = dynamic_cast<EIntLit*>(litExpr)) {
                            string V = genExprC(mul);
                            if (lit->v == 2) return "(" + V + " << 1)";
                            if (lit->v == 4) return "(" + V + " << 2)";
                            if (lit->v == 8) return "(" + V + " << 3)";
                            if (lit->v == 10) return "((" + V + " << 3) + (" + V + " << 1))";
                        }
                        return "";
                    };
                    string res = applyStrength(x->l.get(), x->r.get());
                    if (!res.empty()) return res;
                    // 检查 2 * x
                    if (auto lit = dynamic_cast<EIntLit*>(x->l.get())) {
                        if (lit->v ==       2) return "(" + R + " << 1)";
                        if (lit->v ==       4) return "(" + R + " << 2)";
                        if (lit->v ==       8) return "(" + R + " << 3)";
                        if (lit->v ==      16) return "(" + R + " << 4)";
                        if (lit->v ==      32) return "(" + R + " << 5)";
                        if (lit->v ==      64) return "(" + R + " << 6)";
                        if (lit->v ==     128) return "(" + R + " << 7)";
                        if (lit->v ==     256) return "(" + R + " << 8)";
                        if (lit->v ==     512) return "(" + R + " << 9)";
                        if (lit->v ==    1024) return "(" + R + " << 10)";
                        if (lit->v ==    2048) return "(" + R + " << 11)";
                        if (lit->v ==    4096) return "(" + R + " << 12)";
                        if (lit->v ==    8192) return "(" + R + " << 13)";
                        if (lit->v ==   16384) return "(" + R + " << 14)";
                        if (lit->v ==   32768) return "(" + R + " << 15)";
                        if (lit->v ==   65536) return "(" + R + " << 16)";
                        if (lit->v ==  131072) return "(" + R + " << 17)";
                        if (lit->v ==  262144) return "(" + R + " << 18)";
                        if (lit->v ==  524288) return "(" + R + " << 19)";
                        if (lit->v == 1048576) return "(" + R + " << 20)";

                        if (lit->v == 10) return "((" + R + " << 3) + (" + R + " << 1))";
                        if (lit->v == 20) return "((" + R + " << 4) + (" + R + " << 2))";
                        if (lit->v == 40) return "((" + R + " << 5) + (" + R + " << 3))";
                    }
                }
                if (x->op == "/") {
                    if (auto lit = dynamic_cast<EIntLit*>(x->r.get())) {
                        int k = -1;
                             if (lit->v ==       2) k = 1;
                        else if (lit->v ==       4) k = 2;
                        else if (lit->v ==       8) k = 3;
                        else if (lit->v ==      16) k = 4;
                        else if (lit->v ==      32) k = 5;
                        else if (lit->v ==      64) k = 6;
                        else if (lit->v ==     128) k = 7;
                        else if (lit->v ==     256) k = 8;
                        else if (lit->v ==     512) k = 9;
                        else if (lit->v ==    1024) k = 10;
                        else if (lit->v ==    2048) k = 11;
                        else if (lit->v ==    4096) k = 12;
                        else if (lit->v ==    8192) k = 13;
                        else if (lit->v ==   16384) k = 14;
                        else if (lit->v ==   32768) k = 15;
                        else if (lit->v ==   65536) k = 16;
                        else if (lit->v ==  131072) k = 17;
                        else if (lit->v ==  262144) k = 18;
                        else if (lit->v ==  524288) k = 19;
                        else if (lit->v == 1048576) k = 20;

                        if (k != -1) {
                            if (x->l->ty.isUnsigned) { // 无符号数直接右移
                                return "(" + L + " >> " + to_string(k) + ")";
                            } else { // 有符号数，如果>=0，直接右移；否则加偏移量后再右移
                                int offset = (1 << k) - 1;
                                return "((" + L + " >= 0) ? (" + L + " >> " + to_string(k) + ") : ((" + L + " + " + to_string(offset) + ") >> " + to_string(k) + "))";
                            }
                        }
                    }
                }
                if (x->op == "%") {
                    if (auto lit = dynamic_cast<EIntLit*>(x->r.get())) {
                        int k = -1;
                             if (lit->v ==       2) k = 1;
                        else if (lit->v ==       4) k = 2;
                        else if (lit->v ==       8) k = 3;
                        else if (lit->v ==      16) k = 4;
                        else if (lit->v ==      32) k = 5;
                        else if (lit->v ==      64) k = 6;
                        else if (lit->v ==     128) k = 7;
                        else if (lit->v ==     256) k = 8;
                        else if (lit->v ==     512) k = 9;
                        else if (lit->v ==    1024) k = 10;
                        else if (lit->v ==    2048) k = 11;
                        else if (lit->v ==    4096) k = 12;
                        else if (lit->v ==    8192) k = 13;
                        else if (lit->v ==   16384) k = 14;
                        else if (lit->v ==   32768) k = 15;
                        else if (lit->v ==   65536) k = 16;
                        else if (lit->v ==  131072) k = 17;
                        else if (lit->v ==  262144) k = 18;
                        else if (lit->v ==  524288) k = 19;
                        else if (lit->v == 1048576) k = 20;

                        if (k != -1) {
                            int mask = (1 << k) - 1;
                            string maskStr = to_string(mask);
                            if (x->l->ty.isUnsigned) {
                                // 无符号数直接按位与
                                return "(" + L + " & " + maskStr + ")";
                            } else {
                                // 有符号数：如果大于等于0，按位与；如果小于0，计算负的按位与
                                return "((" + L + " >= 0) ? (" + L + " & " + maskStr + ") : (-((-" + L + ") & " + maskStr + ")))";
                            }
                        }
                    }
                }
            }
            // 统一构建在无副作用或临时变量下的核心运算
            string coreExpr;
            bool powIsDouble = (x->op == "^^") && (x->l->ty.isDouble() || x->r->ty.isDouble() || x->ty.isDouble());
            if (x->op == "^^") coreExpr = powIsDouble ? "pow(_l, _r)" : "__sf_ipow(_l, _r)";
            else if (x->op == "===") coreExpr = "(_l == _r)";
            else if (x->op == "!==") coreExpr = "(_l != _r)";
            else coreExpr = "_l " + x->op + " _r";
            // 有副作用必须用语句表达式求值一次
            if (hasSideEffect(x->l.get()) || hasSideEffect(x->r.get())) {
                string tL = "__typeof__(" + L + ")";
                string tR = "__typeof__(" + R + ")";
                return "({ " + tL + " _l = " + L + "; " +
                       tR + " _r = " + R + "; " + coreExpr + "; })";
            }
            // 没有副作用，直接替换
            if (x->op == "^^") {
                if (powIsDouble) return "pow(" + L + ", " + R + ")";
                return "__sf_ipow(" + L + ", " + R + ")";
            }
            if (x->op == "===") return "(" + L + " == " + R + ")";
            if (x->op == "!==") return "(" + L + " != " + R + ")";
            return "(" + L + " " + x->op + " " + R + ")";
        }
        if (auto x = dynamic_cast<EUnOp*>(e)) {
            string E = genExprC(x->e.get());
            if (x->op == "&") {
                if (auto id = dynamic_cast<EIdent*>(x->e.get())) {
                    string nm = (id->var && id->var->isGlobal) ? ("g_" + id->name) : id->name;
                    return "(&(" + nm + "))";
                }
                return "(&(" + genLValueC(x->e.get()) + "))";
            }
            if (x->op == "*")  return "(*(" + E + "))";
            if (x->op == "!")  return "(!(" + E + "))";
            if (x->op == "~")  return "(~(" + E + "))";
            if (x->op == "-")  return "(-(" + E + "))";
            if (x->op == "++" || x->op == "--") {
                if (optLevel >= 2) {
                    if (auto id = dynamic_cast<EIdent*>(x->e.get())) constVars.erase(id->var);
                    else constVars.clear();
                }
                string LV = genLValueC(x->e.get());
                if (x->op == "++") return "(++(" + LV + "))";
                return "(--(" + LV + "))";
            }
        }
        if (auto x = dynamic_cast<EAssign*>(e)) {
            if (optLevel >= 2) {
                if (x->op == "=") {
                    if (auto id = dynamic_cast<EIdent*>(x->l.get())) {
                        CVal cv;
                        if (evalConstVal(x->r.get(), cv)) constVars[id->var] = cv;
                        else constVars.erase(id->var);
                    } else constVars.clear();
                } else {
                    // 复合赋值：若目标已知常量则就地算出新值
                    if (auto id = dynamic_cast<EIdent*>(x->l.get())) {
                        CVal cur = getConstOf(id->var), rhs;
                        if (cur.k != CVal::UNKNOWN && evalConstVal(x->r.get(), rhs)) {
                            string fakeOp = x->op.substr(0, x->op.size() - 1);
                            CVal nv;
                            if (evalConstBin(cur, rhs, fakeOp, nv)) constVars[id->var] = nv;
                            else constVars.erase(id->var);
                        } else constVars.erase(id->var);
                    } else constVars.clear();
                }
            }
            return "((" + genLValueC(x->l.get()) + ") " + x->op + " (" + genExprC(x->r.get()) + "))";
        }
        if (auto x = dynamic_cast<EIndex*>(e)) {
            if (!x->multiIndex.empty()) {
                string base = genExprC(x->b.get());
                for (auto& idx : x->multiIndex) base += "[" + genExprC(idx.get()) + "]";
                return base;
            }
            if (!x->expandFields.empty()) {
                string base = genExprC(x->b.get());
                string idx = genExprC(x->i.get());
                for (auto& f : x->expandFields) base += "[" + idx + "." + f + "]";
                return base;
            }
            return "((" + genExprC(x->b.get()) + ")[" + genExprC(x->i.get()) + "])";
        }
        if (auto x = dynamic_cast<ECast*>(e)) {
            return "((" + ctypeName(x->ty) + ")(" + genExprC(x->e.get()) + "))";
        }
        if (auto x = dynamic_cast<EPostOp*>(e)) {
            if (optLevel >= 2 && (x->op == "++" || x->op == "--")) {
                if (auto id = dynamic_cast<EIdent*>(x->e.get())) constVars.erase(id->var);
                else constVars.clear();
            }
            return "((" + genLValueC(x->e.get()) + ")" + x->op + ")";
        }
        if (auto x = dynamic_cast<ECall*>(e)) {
            return genCallC(x);
        }
        return "0";
    }

    // 按 cout 默认格式打印一个值；pair/tuple 逐元素打印并用空格分隔
    string genPrintOneC(Type t, const string& ex, bool isCerr) {
        auto put = [&](const string& fmt, const string& arg) -> string {
            if (isCerr) return "fprintf(stderr, \"" + fmt + "\", " + arg + ")";
            return "printf(\"" + fmt + "\", " + arg + ")";
        };
        string spaceCall = isCerr ? "fputc(' ', stderr)" : "putchar(' ')";
        if (t.isPair() || t.isTuple()) {
            vector<string> fields;
            if (t.isPair()) fields = {"first", "second"};
            else for (size_t i = 0; i < t.args.size(); i++) fields.push_back("v" + to_string(i + 1));
            string body;
            for (size_t i = 0; i < fields.size(); i++) {
                if (i) body += spaceCall + "; ";
                body += genPrintOneC(t.args[i], "(" + ex + ")." + fields[i], isCerr) + "; ";
            }
            return body;
        }
        if (t.isDouble()) return put("%g", "(double)(" + ex + ")");
        if (t.ptr > 0) return put("%p", "(void*)(" + ex + ")");
        if (t.b == BT::LL) return put(t.isUnsigned ? "%llu" : "%lld", "(" + ex + ")");
        if (t.b == BT::CHAR) return put("%c", "(int)(" + ex + ")");
        if (t.b == BT::BOOL) return put("%d", "(int)(" + ex + ")");
        return put(t.isUnsigned ? "%u" : "%d", "(" + ex + ")");
    }

    // printf 的 %p 遇到 pair/tuple 时改为逐元素打印
    string genPrintfWithComposite(ECall* call) {
        auto lit = dynamic_cast<EStrLit*>(call->args[0].get());
        if (!lit) return "";
        string fmt = lit->s;
        string out, curFmt;
        vector<string> curArgs;
        bool changed = false;
        size_t ai = 1;
        for (size_t i = 0; i < fmt.size(); ) {
            if (fmt[i] != '%') { curFmt += fmt[i++]; continue; }
            if (i + 1 < fmt.size() && fmt[i + 1] == '%') { curFmt += "%%"; i += 2; continue; }
            size_t st = i++;
            while (i < fmt.size() && string("-+ #0123456789.hlL").find(fmt[i]) != string::npos) i++;
            if (i >= fmt.size()) { curFmt += fmt.substr(st); break; }
            char conv = fmt[i++];
            string spec = fmt.substr(st, i - st);
            Expr* arg = (ai < call->args.size()) ? call->args[ai].get() : nullptr;
            ai++;
            if (conv == 'p' && arg && (arg->ty.isPair() || arg->ty.isTuple())) {
                changed = true;
                if (!curFmt.empty()) {
                    out += "printf(\"" + escapeCString(curFmt) + "\"";
                    for (auto& a : curArgs) out += ", " + a;
                    out += "); ";
                    curFmt.clear(); curArgs.clear();
                }
                out += genPrintOneC(arg->ty, genExprC(arg), false) + "; ";
            } else {
                curFmt += spec;
                if (arg) curArgs.push_back(genExprC(arg));
            }
        }
        if (!curFmt.empty() || !curArgs.empty()) {
            out += "printf(\"" + escapeCString(curFmt) + "\"";
            for (auto& a : curArgs) out += ", " + a;
            out += "); ";
        }
        return changed ? ("({ " + out + "})") : "";
    }

    string genCallC(ECall* call) {
        const string& n = call->name;

        if (n == "printf" && call->args.size() >= 2) {
            string composite = genPrintfWithComposite(call);
            if (!composite.empty()) return composite;
        }

        // 优先检查用户定义的函数
        if (userFunctions.count(n)) {
        	calledFunctions.insert(n);
            string s = n + "(";
            for (size_t i = 0; i < call->args.size(); i++) {
                if (i) s += ", ";
                s += genExprC(call->args[i].get());
            }
            return s + ")";
        }

        // 处理成员方法调用
        if (call->isMethodCall) {
            if (call->args.empty()) return "0";
            
            Type objTy = call->args[0]->ty;
            string cls = objTy.structName;
            
            // 析构函数特判：直接拼上类名
            string fname = (n == "dtor") ? (cls + "_dtor") : (cls + "_" + n);
            
            string s = fname + "(";
            string objStr = genExprC(call->args[0].get());
            
            if (objTy.ptr == 0) {
                s += "&" + objStr; // 只有非指针才加 &
            } else {
                s += objStr;
            }
            
            for (size_t i = 1; i < call->args.size(); i++) {
                s += ", " + genExprC(call->args[i].get());
            }
            return s + ")";
        }

        if (n == "make_pair") {
            string st = ctypeName(call->ty);
            string r = "(" + st + "){";
            if (call->args.size() >= 1) r += genExprC(call->args[0].get());
            else r += "0";
            r += ", ";
            if (call->args.size() >= 2) r += genExprC(call->args[1].get());
            else r += "0";
            r += "}";
            return r;
        }
        if (n == "make_tuple") {
            string st = ctypeName(call->ty);
            string r = "(" + st + "){";
            for (size_t i = 0; i < call->args.size(); i++) {
                if (i) r += ", ";
                r += genExprC(call->args[i].get());
            }
            r += "}";
            return r;
        }

        if (n == "sort") {
            if (call->args.size() == 2)
                return "__sf_sort_asc(" + genExprC(call->args[0].get()) + ", "
                     + genExprC(call->args[1].get()) + ")";
            if (call->args.size() == 3) {
                string cmp = genExprC(call->args[2].get());
                if (cmp == "less")
                    return "__sf_sort_asc(" + genExprC(call->args[0].get()) + ", "
                         + genExprC(call->args[1].get()) + ")";
                if (cmp == "greater")
                    return "__sf_sort_desc(" + genExprC(call->args[0].get()) + ", "
                         + genExprC(call->args[1].get()) + ")";
                return "__sf_sort_cmp(" + genExprC(call->args[0].get()) + ", "
                     + genExprC(call->args[1].get()) + ", " + cmp + ")";
            }
            error("sort 参数个数错误");
            return "0";
        }
        if (n == "reverse") {
            if (call->args.size() == 2)
                return "__sf_reverse(" + genExprC(call->args[0].get()) + ", "
                     + genExprC(call->args[1].get()) + ")";
            return "0";
        }
        if (n == "swap" && call->args.size() == 2) {
            bool same = (call->args[0]->ty == call->args[1]->ty);
            string macro = same ? "__sf_swap" : "__sf_swap_typed";
            return macro + "(" + genExprC(call->args[0].get()) + ", "
                 + genExprC(call->args[1].get()) + ")";
        }
        if (n == "max" && call->args.size() == 2)
            return "__sf_max(" + genExprC(call->args[0].get()) + ", "
                 + genExprC(call->args[1].get()) + ")";
        if (n == "min" && call->args.size() == 2)
            return "__sf_min(" + genExprC(call->args[0].get()) + ", "
                 + genExprC(call->args[1].get()) + ")";
        if (n == "middle" && call->args.size() == 3)
            return "__sf_middle(" + genExprC(call->args[0].get()) + ", "
                 + genExprC(call->args[1].get()) + ", "
                 + genExprC(call->args[2].get()) + ")";
        if (n == "abs" && call->args.size() == 1)
            return "__sf_abs(" + genExprC(call->args[0].get()) + ")";
        if (n == "sqrt" && call->args.size() == 1)
            return "__sf_sqrt(" + genExprC(call->args[0].get()) + ")";
        if (n == "pow" && call->args.size() == 2) {
            bool isInt = call->args[0]->ty.isIntLike() && call->args[1]->ty.isIntLike();
            if (isInt)
                return "__sf_ipow(" + genExprC(call->args[0].get()) + ", "
                     + genExprC(call->args[1].get()) + ")";
            return "__sf_fpow(" + genExprC(call->args[0].get()) + ", "
                 + genExprC(call->args[1].get()) + ")";
        }
        if (n == "floor" && call->args.size() == 1)
            return "__sf_floor(" + genExprC(call->args[0].get()) + ")";
        if (n == "ceil" && call->args.size() == 1)
            return "__sf_ceil(" + genExprC(call->args[0].get()) + ")";
        // 二分查找与最值
        if (n == "lower_bound" || n == "upper_bound") {
            string macro = (n == "lower_bound") ? "__sf_lower_bound" : "__sf_upper_bound";
            if (call->args.size() == 3) {
                return macro + "(" + genExprC(call->args[0].get()) + ", " + genExprC(call->args[1].get()) + ", " + genExprC(call->args[2].get()) + ", __sf_less_default)";
            } else if (call->args.size() == 4) {
                string cmp = genExprC(call->args[3].get());
                if (cmp == "less") cmp = "__sf_less_default";
                else if (cmp == "greater") cmp = "__sf_greater_default";
                return macro + "(" + genExprC(call->args[0].get()) + ", " + genExprC(call->args[1].get()) + ", " + genExprC(call->args[2].get()) + ", " + cmp + ")";
            }
        }
        if (n == "max_element" || n == "min_element") {
            string macro = (n == "max_element") ? "__sf_max_element" : "__sf_min_element";
            if (call->args.size() == 2) {
                return macro + "(" + genExprC(call->args[0].get()) + ", " + genExprC(call->args[1].get()) + ", __sf_less_default)";
            } else if (call->args.size() == 3) {
                string cmp = genExprC(call->args[2].get());
                if (cmp == "less") cmp = "__sf_less_default";
                else if (cmp == "greater") cmp = "__sf_greater_default";
                return macro + "(" + genExprC(call->args[0].get()) + ", " + genExprC(call->args[1].get()) + ", " + cmp + ")";
            }
        }
        if (n == "unique" && call->args.size() == 2) {
            return "__sf_unique(" + genExprC(call->args[0].get()) + ", " + genExprC(call->args[1].get()) + ")";
        }
        if (n == "srand" && call->args.size() == 1) {
            return "srand(" + genExprC(call->args[0].get()) + ")";
        }
        if (n == "rand" && call->args.size() == 0) {
            return "rand()";
        }
        if (n == "shuffle") {
            if (call->args.size() == 2) {
                return "__sf_shuffle(" + genExprC(call->args[0].get()) + ", " + genExprC(call->args[1].get()) + ", rand)";
            } else if (call->args.size() == 3) {
                return "__sf_shuffle(" + genExprC(call->args[0].get()) + ", " + genExprC(call->args[1].get()) + ", " + genExprC(call->args[2].get()) + ")";
            }
        }

        // 求和、填充、字符判断、素数
        if (n == "sum" && call->args.size() == 2) {
            return "__sf_sum(" + genExprC(call->args[0].get()) + ", " + genExprC(call->args[1].get()) + ")";
        }
        if (n == "fill" && call->args.size() == 3) {
            return "__sf_fill(" + genExprC(call->args[0].get()) + ", " + genExprC(call->args[1].get()) + ", " + genExprC(call->args[2].get()) + ")";
        }
        if ((n == "isupper" || n == "islower" || n == "isalpha" || n == "isdigit" || n == "isprime") && call->args.size() == 1) {
            return "__sf_" + n + "(" + genExprC(call->args[0].get()) + ")";
        }

        // 普通函数调用（用户函数 + 库函数）
        string s = n + "(";
        for (size_t i = 0; i < call->args.size(); i++) {
            if (i) s += ", ";
            s += genExprC(call->args[i].get());
        }
        return s + ")";
    }

    string printfFormat(const Type& t) {
        if (t.isDouble()) return "%g";
        if (t.ptr > 0) return "%p";
        if (t.b == BT::LL) return t.isUnsigned ? "%llu" : "%lld";
        if (t.b == BT::BOOL) return "%d";
        return t.isUnsigned ? "%u" : "%d";
    }

    void genStmtC(Stmt* s) {
        if (!s) return;
        if (auto x = dynamic_cast<SBlock*>(s)) {
            *cw << "{\n";
            for (auto& st : x->body) genStmtC(st.get());
            *cw << "}\n";
        }
        else if (auto x = dynamic_cast<SExpr*>(s)) {
            *cw << "    " << genExprC(x->e.get()) << ";\n";
        }
        else if (auto x = dynamic_cast<SDecl*>(s)) {
            if (x->items.empty()) return;
            *cw << "    ";
            Type baseTy = x->items[0].v->ty;
            baseTy.ptr = 0; // 只保留基础类型
            *cw << ctypeName(baseTy) << " ";
            for (size_t k = 0; k < x->items.size(); k++) {
                if (k != 0) *cw << ", ";
                auto& it = x->items[k];
                Var* v = it.v;
                
                for (int i = 0; i < v->ty.ptr; i++) *cw << "*"; // 输出 *
                *cw << v->name;
                
                for (int d : v->dims) {
                    if (d > 0) *cw << "[" << d << "]";
                    else *cw << "[]";
                }
                if (it.hasList) {
                    *cw << " = {";
                    for (size_t i = 0; i < it.initList.size(); i++) {
                        if (i) *cw << ", ";
                        *cw << genExprC(it.initList[i].get());
                    }
                    *cw << "}";
                } else if (it.init) {
                    if (optLevel >= 2 && v->dims.empty() && !v->ty.isStruct()) {
                        CVal cv;
                        if (evalConstVal(it.init.get(), cv)) constVars[v] = cv;
                        else constVars[v] = CVal();
                    }
                    if (auto il = dynamic_cast<EInitList*>(it.init.get())) {
                        *cw << " = " << genInitListAs(v->ty, il);
                    } else if (v->ty.isStruct()) {
                        *cw << ";\n";
                        string ctor = v->ty.structName + "_ctor";
                        *cw << "    " << ctor << "(&" << v->name;
                        if (auto call = dynamic_cast<ECall*>(it.init.get())) {
                            for (auto& arg : call->args) *cw << ", " << genExprC(arg.get());
                        }
                        *cw << ")";
                    } else {
                        *cw << " = " << genExprC(it.init.get());
                    }
                }
            }
            *cw << ";\n";
        }
        else if (auto x = dynamic_cast<SIf*>(s)) {
            *cw << "    if (" << genExprC(x->cond.get()) << ") {\n";
            genStmtC(x->thenS.get());
            *cw << "    }\n";
            if (x->elseS) {
                *cw << "    else {\n";
                genStmtC(x->elseS.get());
                *cw << "    }\n";
            }
        }
        else if (auto x = dynamic_cast<SWhile*>(s)) {
            *cw << "    while (" << genExprC(x->cond.get()) << ") {\n";
            genStmtC(x->body.get());
            *cw << "    }\n";
        }
        else if (auto x = dynamic_cast<SDoWhile*>(s)) {
            *cw << "    do {\n";
            genStmtC(x->body.get());
            *cw << "    } while (" << genExprC(x->cond.get()) << ");\n";
        }
        else if (auto x = dynamic_cast<SFor*>(s)) {
            bool unrolled = false;
            
            // ★ -O1 优化：循环展开
            if (optLevel >= 1 && x->cond && x->init && x->step) {
                auto decl = dynamic_cast<SDecl*>(x->init.get());
                auto condOp = dynamic_cast<EBinOp*>(x->cond.get());
                
                if (decl && condOp && condOp->op == "<") {
                    auto bound = dynamic_cast<EIntLit*>(condOp->r.get());
                    if (bound && bound->v > 0 && bound->v <= 8) {
                        if (!hasBreakOrContinue(x->body.get())) {
                            unrolled = true;
                            int count = (int)bound->v;
                            
                            *cw << "    {\n";
                            // 1. 生成初始化（处理多变量声明）
                            Type baseTy = decl->items[0].v->ty;
                            baseTy.ptr = 0;
                            *cw << "        " << ctypeName(baseTy) << " ";
                            for (size_t i = 0; i < decl->items.size(); i++) {
                                if (i) *cw << ", ";
                                auto& it = decl->items[i];
                                for (int j = 0; j < it.v->ty.ptr; j++) *cw << "*";
                                *cw << it.v->name;
                                if (it.init) *cw << " = " << genExprC(it.init.get());
                            }
                            *cw << ";\n";
                            
                            // 2. 依次生成循环体与步进
                            for (int k = 0; k < count; k++) {
                                *cw << "        {\n";
                                genStmtC(x->body.get());
                                *cw << "        }\n";
                                
                                // 每一轮都执行步进，保证外部变量最终数值正确
                                *cw << "        " << genExprC(x->step.get()) << ";\n";
                            }
                            *cw << "    }\n";
                        }
                    }
                }
            }
            
            if (!unrolled) {
                // 原有的未优化生成逻辑
                *cw << "    for (";
                if (x->init) {
                    if (auto* decl = dynamic_cast<SDecl*>(x->init.get())) {
                        Type baseTy = decl->items[0].v->ty;
                        baseTy.ptr = 0;
                        *cw << ctypeName(baseTy) << " ";
                        for (size_t i = 0; i < decl->items.size(); i++) {
                            if (i) *cw << ", ";
                            auto& it = decl->items[i];
                            for (int j = 0; j < it.v->ty.ptr; j++) *cw << "*";
                            *cw << it.v->name;
                            if (it.init) *cw << " = " << genExprC(it.init.get());
                        }
                    } else if (auto* ex = dynamic_cast<SExpr*>(x->init.get())) {
                        *cw << genExprC(ex->e.get());
                    }
                }
                *cw << "; ";
                if (x->cond) *cw << genExprC(x->cond.get());
                *cw << "; ";
                if (x->step) *cw << genExprC(x->step.get());
                *cw << ") {\n";
                genStmtC(x->body.get());
                *cw << "    }\n";
            }
        }
        else if (auto x = dynamic_cast<SReturn*>(s)) {
            *cw << "    return ";
            if (x->e) *cw << genExprC(x->e.get());
            else *cw << "0";
            *cw << ";\n";
        }
        else if (dynamic_cast<SBreak*>(s))    *cw << "    break;\n";
        else if (dynamic_cast<SContinue*>(s)) *cw << "    continue;\n";
        else if (auto x = dynamic_cast<SCout*>(s)) {
            *cw << "    {\n";
            for (auto& it : x->items) {
                if (it.special == "endl") {
                    if (x->isCerr) *cw << "        fputc('\\n', stderr); fflush(stderr);\n";
                    else           *cw << "        putchar('\\n'); fflush(NULL);\n";
                }
                else if (it.special == "flush") {
                    if (x->isCerr) *cw << "        fflush(stderr);\n";
                    else           *cw << "        fflush(NULL);\n";
                }
                else {
                    Type t = it.e->ty;
                    string ex = genExprC(it.e.get());
                    
                    if (t.isPair() || t.isTuple()) {
                        *cw << "        " << genPrintOneC(t, ex, x->isCerr) << ";\n";
                    }
                    else if (dynamic_cast<EStrLit*>(it.e.get())) {
                        if (x->isCerr) *cw << "        fputs(" << ex << ", stderr);\n";
                        else           *cw << "        printf(\"%s\", " << ex << ");\n";
                    }
                    else if (t.ptr > 0) {
                        warn("第 " + to_string(it.e->line) + " 行: 直接输出地址，可能引发问题");
                        if (x->isCerr) *cw << "        fprintf(stderr, \"%p\", (void*)(" << ex << "));\n";
                        else           *cw << "        printf(\"%p\", (void*)(" << ex << "));\n";
                    }
                    else if (t.isDouble()) {
                        if (x->isCerr) *cw << "        fprintf(stderr, \"%g\", (double)(" << ex << "));\n";
                        else           *cw << "        printf(\"%g\", (double)(" << ex << "));\n";
                    }
                    else if (t.b == BT::LL) {
                        if (t.isUnsigned) {
                            if (x->isCerr) *cw << "        __sf_fprint_ull(stderr, (unsigned long long)(" << ex << "));\n";
                            else           *cw << "        __sf_print_ull((unsigned long long)(" << ex << "));\n";
                        } else {
                            if (x->isCerr) *cw << "        __sf_fprint_ll(stderr, (long long)(" << ex << "));\n";
                            else           *cw << "        __sf_print_ll((long long)(" << ex << "));\n";
                        }
                    }
                    else if (t.b == BT::CHAR) {
					    if (x->isCerr) *cw << "        fputc((char)(" << ex << "), stderr);\n";
					    else           *cw << "        putchar((char)(" << ex << "));\n";
					}
                    else if (t.isUnsigned) {
                        if (x->isCerr) *cw << "        fprintf(stderr, \"%u\", (unsigned int)(" << ex << "));\n";
                        else           *cw << "        printf(\"%u\", (unsigned int)(" << ex << "));\n";
                    }
                    else {
                        if (x->isCerr) *cw << "        fprintf(stderr, \"%d\", (int)(" << ex << "));\n";
                        else           *cw << "        printf(\"%d\", (int)(" << ex << "));\n";
                    }
                }
            }
            *cw << "    }\n";
        }
        else if (auto x = dynamic_cast<SCin*>(s)) {
            *cw << "    {\n";
            for (auto& e : x->items) {
                Type t = e->ty;
                string a = genExprC(e.get());
                if (t.isDouble())
                    *cw << "        scanf(\"%lf\", &(" << a << "));\n";
                else if (t.b == BT::LL)
                    *cw << "        scanf(\"" << (t.isUnsigned ? "%llu" : "%lld")
                        << "\", &(" << a << "));\n";
                else if (t.b == BT::BOOL)
                    *cw << "        { int _b; scanf(\"%d\", &_b); (" << a << ") = (_b != 0); }\n";
                else
                    *cw << "        scanf(\"" << (t.isUnsigned ? "%u" : "%d")
                        << "\", &(" << a << "));\n";
            }
            *cw << "    }\n";
        }
    }

    // ==========================================================
    //  主流程
    // ==========================================================
    // ---------- 内置库按需注入 ----------
    static vector<string> collectBuiltinNames(const string& s) {
        vector<string> out;
        size_t p = 0;
        while (p < s.size()) {
            size_t k = s.find("__sf_", p);
            if (k == string::npos) break;
            size_t e = k + 5;
            while (e < s.size() && (isalnum((unsigned char)s[e]) || s[e] == '_')) e++;
            out.push_back(s.substr(k, e - k));
            p = e;
        }
        return out;
    }

    static bool hasAnyToken(const string& s, initializer_list<const char*> toks) {
        for (auto t : toks) if (s.find(t) != string::npos) return true;
        return false;
    }

    // 只注入用户代码实际用到（含依赖）的内置库片段；同时按需生成标准头文件包含
    string buildBuiltinCode(const string& userCode, string& includes) {
        struct Piece {
            string code;
            vector<string> defs;
            vector<string> deps;
        };
        vector<Piece> pieces;
        map<string, int> byName;

        istringstream in(BUILTIN_LIB);
        string line, cur, comments;
        bool inMacro = false, inFunc = false;
        int funcBrace = 0;
        vector<string> curDefs;

        auto flush = [&]() {
            if (cur.empty()) { comments.clear(); curDefs.clear(); return; }
            Piece pc;
            pc.code = comments + cur;
            pc.defs = curDefs;
            auto all = collectBuiltinNames(pc.code);
            for (auto& n : all) {
                if (find(pc.defs.begin(), pc.defs.end(), n) == pc.defs.end())
                    pc.deps.push_back(n);
            }
            for (auto& d : pc.defs) byName[d] = (int)pieces.size();
            pieces.push_back(pc);
            cur.clear(); comments.clear(); curDefs.clear();
        };

        while (getline(in, line)) {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            string t = trimPP(line);
            if (t.empty()) continue;

            if (inMacro) {
                cur += line + "\n";
                if (line.empty() || line.back() != '\\') { inMacro = false; flush(); }
                continue;
            }
            if (inFunc) {
                cur += line + "\n";
                for (char ch : t) {
                    if (ch == '{') funcBrace++;
                    else if (ch == '}') funcBrace--;
                }
                if (funcBrace <= 0) { inFunc = false; flush(); }
                continue;
            }
            if (t.compare(0, 2, "/*") == 0 || t[0] == '*') {
                if (cur.empty()) comments += line + "\n";
                else cur += line + "\n";
                continue;
            }
            if (t.compare(0, 8, "#define ") == 0) {
                size_t st = 8;
                while (st < t.size() && (isalnum((unsigned char)t[st]) || t[st] == '_')) st++;
                if (t.compare(8, 5, "__sf_") == 0) curDefs.push_back(t.substr(8, st - 8));
                cur += line + "\n";
                if (line.back() == '\\') inMacro = true;
                else flush();
                continue;
            }
            if (t.compare(0, 6, "static") == 0 && t.find("__sf_") != string::npos) {
                size_t k = t.find("__sf_");
                size_t e = k + 5;
                while (e < t.size() && (isalnum((unsigned char)t[e]) || t[e] == '_')) e++;
                if (e < t.size() && t[e] == '(') curDefs.push_back(t.substr(k, e - k));
                cur += line + "\n";
                funcBrace = 0;
                for (char ch : t) {
                    if (ch == '{') funcBrace++;
                    else if (ch == '}') funcBrace--;
                }
                inFunc = (funcBrace > 0);
                if (!inFunc) flush();
                continue;
            }
            cur += line + "\n";
        }
        flush();

        // 从用户代码用到的符号出发，求依赖闭包
        set<string> need;
        vector<string> stack = collectBuiltinNames(userCode);
        while (!stack.empty()) {
            string n = stack.back(); stack.pop_back();
            auto it = byName.find(n);
            if (it == byName.end() || need.count(n)) continue;
            need.insert(n);
            for (auto& d : pieces[it->second].deps) stack.push_back(d);
        }

        string builtin;
        for (auto& pc : pieces) {
            bool used = false;
            for (auto& d : pc.defs) if (need.count(d)) used = true;
            if (used) builtin += pc.code;
        }

        string all = builtin + "\n" + userCode;
        includes.clear();
        if (hasAnyToken(all, {"printf", "scanf", "putchar", "getchar", "fputc", "fprintf",
                              "fputs", "puts", "FILE", "stderr", "stdout", "stdin",
                              "fflush", "sprintf", "snprintf", "fread", "fwrite",
                              "fopen", "fclose"}))
            includes += "#include <stdio.h>\n";
        if (hasAnyToken(all, {"malloc", "calloc", "realloc", "free", "abort", "exit",
                              "rand", "srand", "labs", "atoi", "atoll", "strtol",
                              "system", "qsort"}))
            includes += "#include <stdlib.h>\n";
        if (hasAnyToken(all, {"strcpy", "strlen", "strcmp", "strcat", "strncpy",
                              "memcpy", "memset", "memmove", "memcmp"}))
            includes += "#include <string.h>\n";
        if (hasAnyToken(all, {"sqrt", "pow", "floor", "ceil", "fabs", "sin", "cos",
                              "tan", "log", "exp", "fmod", "round", "fmin", "fmax"}))
            includes += "#include <math.h>\n";
        if (includes.empty()) includes = "#include <stdio.h>\n";
        return builtin;
    }

    void addInitialDefine(const string& name, const string& value) {
        MacroDef md; md.name = name; md.body = value;
        macros[name] = md;
    }

    bool compile(const string& src, const string& outPath) {
        string pp;
        if (!preprocess(src, pp)) {
            setColorRed();
            for (auto& e : errors) cerr << e << endl;
            resetColor();
            return false;
        }
        Lexer lx(pp);
        lx.lex();
        if (!lx.err.empty()) {
            printError("错误：" + lx.err);
            return false;
        }
        toks = move(lx.out);
        p = 0;

        parseProgram();

        // -O0 优化：死代码消除
		if (optLevel >= 0) {
		    calledFunctions.insert("main"); // main 必保留
		    bool changed = true;
		    // 由于存在互相调用，需要传递闭包
		    while (changed) {
		        changed = false;
		        for (auto it = userFunctions.begin(); it != userFunctions.end(); ) {
		            if (calledFunctions.count(it->first) == 0) {
		                // 如果没被调用，还需要检查它内部调用的函数是否因此孤立
		                it = userFunctions.erase(it);
		                changed = true;
		            } else {
		                ++it;
		            }
		        }
		    }
		}

        if (!errors.empty()) {
            setColorRed();
            for (auto& e : errors) cerr << e << endl;
            resetColor();
            return false;
        }

        // 输出 C 代码（内置 std 支持与头文件均按需导入）
        string cPath = outPath + ".c";
        string userCode;
        userCode += "/* 自动生成的复合类型 */\n";
        userCode += typedefs.str();
        userCode += "\n/* 用户代码 */\n";
        userCode += ccode.str();
        for (auto& _pr : funcCodeMap) {
            if (methodFuncs.count(_pr.first)) {
                userCode += _pr.second;            // 类方法无条件输出
            } else if (optLevel >= 0) {
                if (calledFunctions.count(_pr.first)) userCode += _pr.second;
            } else {
                userCode += _pr.second;            // 未开启优化时全部输出
            }
        }
        userCode += cfunc.str();

        string includes;
        string builtin = buildBuiltinCode(userCode, includes);
        {
            ofstream of(cPath);
            if (!of) {
                printError("错误：无法写入 " + cPath);
                return false;
            }
            of << includes << "\n";
            of << builtin;
            of << "\n";
            of << userCode;
        }

        // 输出警告
        if (!warnings.empty() && !suppressWarnings) {
            setColorYellow();
            for (auto& w : warnings) cerr << w << endl;
            resetColor();
        }
        
        // 如果启用了 -Werror 且有警告，则终止编译
        if (warningsAsErrors && !warnings.empty()) {
            setColorRed();
            cerr << "编译失败：存在 " << warnings.size() << " 个警告" << endl;
            resetColor();
            // 可选择保留生成的 .c 文件供调试，这里为了整洁选择删除
            remove(cPath.c_str());
            return false;
        }
        string cmd;
        if (optLevel != -1) {
            string optFlag = "-O" + to_string(optLevel);
            cmd = "gcc -std=gnu99 " + optFlag + " -o \"" + outPath + "\" \"" + cPath + "\" -lm";
        }
        else cmd = "gcc -std=gnu99 -o \"" + outPath + "\" \"" + cPath + "\" -lm";
        int r = system(cmd.c_str());
        if (r != 0) {
            printError("错误：gcc 编译失败，C 文件保留在: " + cPath);
            return false;
        }
        if (!keepC) remove(cPath.c_str());
        return true;
    }

    void checkCallArgs(ECall* call) {
        // 如果是成员方法，从类的方法表中获取签名
        FunctionSig sig;
        bool found = false;

        if (call->isMethodCall) {
            if (call->args.empty()) return;
            Type objTy = call->args[0]->ty;
            if (objTy.ptr > 0) objTy.ptr--;
            
            if (objTy.isStruct()) {
                auto it = records.find(objTy.structName);
                if (it != records.end()) {
                    auto mIt = it->second.methods.find(call->name);
                    if (mIt != it->second.methods.end()) {
                        sig = mIt->second;
                        found = true;
                    }
                }
            }
        } else {
            auto it = userFunctions.find(call->name);
            if (it != userFunctions.end()) {
                sig = it->second;
                found = true;
            }
        }

        if (!found) return; // 内置函数或未找到，暂不检查

        // 成员方法实际传参时，args[0] 是 this 指针，所以比较时要减 1
        size_t offset = call->isMethodCall ? 1 : 0;
        if (call->args.size() - offset != sig.params.size()) {
            error("第 " + to_string(call->line) + " 行: 函数/方法 '" + call->name + "' 期望 " + 
                  to_string(sig.params.size()) + " 个参数，但传入了 " + to_string(call->args.size() - offset) + " 个");
            return;
        }

        for (size_t i = 0; i < sig.params.size(); i++) {
            Type at = call->args[i + offset]->ty; // 跳过 this
            Type pt = sig.params[i].ty;

            if (at == pt) continue;
            // 检查 void 参数
            if (at.isVoid()) {
                error("第 " + to_string(call->line) + " 行: '" + call->name + "' 的第 " + to_string(i+1) + " 个参数不能是 void 类型");
                continue;
            }
            if (pt.ptr > 0 && at.ptr == 0) {
                error("第 " + to_string(call->line) + " 行: '" + call->name + "' 的第 " + to_string(i+1) + " 个参数期望指针，但传入了非指针");
            } else if (pt.ptr == 0 && at.ptr > 0) {
                error("第 " + to_string(call->line) + " 行: '" + call->name + "' 的第 " + to_string(i+1) + " 个参数期望非指针，但传入了指针");
            } else if (pt.ptr != at.ptr) {
                warn("第 " + to_string(call->line) + " 行: '" + call->name + "' 的第 " + to_string(i+1) + " 个参数指针层级不匹配");
            } else if (pt.b != at.b) {
                warn("第 " + to_string(call->line) + " 行: '" + call->name + "' 的第 " + to_string(i+1) + " 个参数类型不匹配，将发生隐式转换");
            }
        }
    }
};

// ============================================================
//  6. 入口
// ============================================================
int main(int argc, char** argv) {
    initColor();
    bool suppressWarnings = false;
    bool warningsAsErrors = false;
    bool keepC = false;
    int optLevel = -1;  // 优化等级

    vector<pair<string, string> > initialDefines;
    bool onlineJudge = false;

    string srcPath, outPath = "a.exe";
    for (int i = 1; i < argc; i++) {
        string a = argv[i];
        if (a == "-o") {
            if (i + 1 >= argc) {
                printError("错误 -o 需要一个输出文件名");
                return 1;
            }
            outPath = argv[++i];
        } else if (a == "-h" || a == "--help") {
            cout << "  ++g 编译器使用帮助\n";
            cout << "用法: " << argv[0] << " [选项] <source.cqq>\n";
            cout << "  -o <file>      指定输出文件名 (默认 a.exe)\n";
            cout << "  -O0            关闭优化\n";
            cout << "  -O1            O0优化 + 常量折叠 + 强度削弱 + 小循环展开\n";
            cout << "  -O2            O1优化 + 死代码消除 + 常量分支删除 + 累加循环折叠\n";
            cout << "  -w             屏蔽所有警告信息\n";
            cout << "  -Werror        将警告视为错误，有警告时编译失败\n";
            cout << "  -D<X>[=Y]      定义宏 X（等价于 #define X Y，Y 可省略）\n";
            cout << "  -DONLINE_JUDGE=hywoi  评测环境：出现 #pragma 或手动定义 ONLINE_JUDGE 即 CE\n";
            cout << "  -keep-c        调试：保留生成的中间 .c 文件\n";
            cout << "  -h, --help     显示帮助\n";
            cout << "预处理：支持 #define / #undef / #pragma；#pragma 支持 O0/O1/O2、w、-Werror、D/U。\n";
            cout << "运算符：幂指运算符为 ^^（右结合），^ 仍为按位异或。\n";
            return 0;
        } else if (a == "-w") {
            suppressWarnings = true;
        } else if (a == "-Werror") {
            warningsAsErrors = true;
        } else if (a == "-keep-c") {
            keepC = true;
        } else if (a == "-O0") optLevel = 0;
        else if (a == "-O1") optLevel = 1;
        else if (a == "-O2") optLevel = 2;
        else if (a.rfind("-D", 0) == 0) {
            string rest = a.substr(2);
            if (rest.empty() || !(isalpha((unsigned char)rest[0]) || rest[0] == '_')) {
                printError("错误：非法的 -D 参数 '" + a + "'");
                return 1;
            }
            size_t eq = rest.find('=');
            string name = (eq == string::npos) ? rest : rest.substr(0, eq);
            string val  = (eq == string::npos) ? "" : rest.substr(eq + 1);
            for (size_t j = 0; j < name.size(); j++) {
                if (!(isalnum((unsigned char)name[j]) || name[j] == '_')) {
                    printError("错误：非法的宏名 '" + name + "'");
                    return 1;
                }
            }
            if (name == "ONLINE_JUDGE" && val == "hywoi") onlineJudge = true;
            initialDefines.push_back(make_pair(name, val));
        } else if (!a.empty() && a[0] == '-') {
            printError("错误未知选项 " + a);
            return 1;
        }
        else {
            if (!srcPath.empty()) {
                printError("错误数据不支持一次编译多个源文件 (已经指定了 '" + srcPath + "')");
                return 1;
            }
            srcPath = a;
        }
    }
    if (srcPath.empty()) {
        printError("错误未指定源文件");
        cerr << "用法: " << argv[0] << " [选项] <source.cqq>\n";
        return 1;
    }
    ifstream f(srcPath);
    if (!f) {
        printError("错误无法打开源文件: " + srcPath);
        return 1;
    }
    stringstream ss; ss << f.rdbuf();

    Compiler c;
    c.optLevel = optLevel;
    c.suppressWarnings = suppressWarnings;
    c.warningsAsErrors = warningsAsErrors;
    c.onlineJudge = onlineJudge;
    c.keepC = keepC;
    for (size_t i = 0; i < initialDefines.size(); i++)
        c.addInitialDefine(initialDefines[i].first, initialDefines[i].second);
    if (!c.compile(ss.str(), outPath)) return 1;
    cout << "编译成功: " << outPath << endl;
    return 0;
}
