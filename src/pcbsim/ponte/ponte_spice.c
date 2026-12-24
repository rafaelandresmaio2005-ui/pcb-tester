/* Ponte em C entre a libngspice e a co-simulação do pcbsim (cosim.py).
 *
 * A libngspice chama GetVSRCData (valor de cada fonte `external`) em cada iteração de
 * Newton de cada ponto, GetSyncData duas vezes por ponto e SendData uma vez por ponto.
 * Em Python cada chamada custava ~1 µs de ctypes mais o GIL, mais do que o próprio
 * ngspice a resolver o ponto. Aqui ficam em C: o fio do ngspice nunca entra no Python
 * durante o transitório. O Python só escreve os valores das fontes (ponte_fonte), deixa
 * andar até ao fim do passo (ponte_lancar/ponte_esperar) e lê as amostras (ponte_ler).
 *
 * Não muda nada no cálculo: as mesmas fontes, os mesmos passos e as mesmas regras do
 * `_sinc` do cosim.py (o teste compara as duas). Sem dependências além da libc/pthread.
 * Compila-se com `cc -O2 -shared -fPIC -pthread` (ponte.py).
 */
#include <math.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <errno.h>
#include <sys/time.h>
#include <time.h>

#define MAX_FONTES 2048
#define MAX_SONDAS 1024
#define MAX_NOME 128
#define DEPOIS 1e-7   /* o primeiro ponto a seguir a uma mudança no início de um passo (s) */
#define PRIMEIRO 1e-8 /* o passo a seguir a um flanco; daí o ngspice cresce-o sozinho (PRIMEIRO_S no cosim.py) */

/* Estruturas da libngspice (sharedspice.h). */
typedef struct { char *name; double creal; double cimag; bool is_scale; bool is_complex; } vecvalues;
typedef struct { int veccount; int vecindex; vecvalues **vecsa; } vecvaluesall;
typedef int (*send_data_py)(vecvaluesall *, int, int, void *);
typedef int (*get_vsrc_py)(double *, double, char *, int, void *);
typedef int (*get_sync_py)(double, double *, double, int, int, int, void *);
typedef bool (*set_bkpt)(double);

typedef struct {
    double *t, *v;
    int cap, ini, n;
} anel;

/* Uma mudança de uma fonte a meio de um passo: em `t` passa a valer `v`. */
typedef struct {
    double t, v;
    int k;         /* a fonte */
    int ordem;     /* em tempos iguais, a ordem por que chegaram */
    int ant, prox; /* a mudança anterior e a seguinte da mesma fonte (-1 = não há) */
} evento;

static struct {
    pthread_mutex_t m;
    pthread_cond_t andar;   /* o ngspice espera aqui pelo fim do passo seguinte */
    pthread_cond_t chegou_c; /* o Python espera aqui que o ngspice chegue ao fim do passo */
    int ativa;              /* há uma co-simulação: as chamadas são tratadas aqui */
    int mudou;              /* uma fonte mudou no início do passo, em t_mudou */
    double t_mudou;
    int parar;
    int chegou;
    double limite, t, fino_ate, passo_max, janela_fina, desligado;
    /* fontes */
    int nfontes;
    char nome_fonte[MAX_FONTES][MAX_NOME];
    const char *ptr_fonte[MAX_FONTES]; /* endereço do nome que o ngspice passa (cache) */
    double valor[MAX_FONTES];
    /* PWM: com hz > 0 a fonte vale `valor` durante `alto` (0 a 1) de cada período, que começa em `fase`. */
    double onda_hz[MAX_FONTES], onda_alto[MAX_FONTES], onda_fase[MAX_FONTES];
    int nondas;             /* quantas fontes têm onda */
    /* Mudanças dentro do passo, por ordem de tempo; no fim dele o último valor passa para `valor`. */
    evento *ev;
    int nev, cap_ev, ev_lancados;
    int ev_pri[MAX_FONTES]; /* a primeira mudança da fonte (-1 = não há) */
    int ev_cur[MAX_FONTES]; /* a que vale no instante que o ngspice está a calcular (-1 = ainda nenhuma) */
    int ev_g;               /* quantas já passaram, para o tamanho do passo */
    double t_ev;            /* quando foi a última dos passos anteriores */
    /* sondas */
    int nsondas;
    char nome_sonda[MAX_SONDAS][MAX_NOME];
    double ultimo[MAX_SONDAS];
    int tem_ultimo[MAX_SONDAS];
    anel amostras[MAX_SONDAS];
    int indice[MAX_SONDAS]; /* posição da sonda no vetor do ngspice (-1 = não está) */
    int i_tempo;
    int mapa_ok;
    int cap_amostras;
    /* Fora de uma co-simulação com a ponte (o `correr` do spice.py, ou a co-simulação em
     * Python com PCBSIM_PONTE=0), as chamadas passam para as funções do Python. */
    send_data_py py_dados;
    get_vsrc_py py_fonte;
    get_sync_py py_sinc;
    set_bkpt quebra;        /* ngSpice_SetBkpt */
} P = { PTHREAD_MUTEX_INITIALIZER, PTHREAD_COND_INITIALIZER, PTHREAD_COND_INITIALIZER };

/* --- uso pelo Python ------------------------------------------------------------------ */

void ponte_definir_py(send_data_py dados, get_vsrc_py fonte, get_sync_py sinc) {
    P.py_dados = dados; P.py_fonte = fonte; P.py_sinc = sinc;
}

void ponte_definir_quebra(set_bkpt f) { P.quebra = f; }

void ponte_iniciar(double passo_max, double janela_fina, double desligado, int cap_amostras) {
    pthread_mutex_lock(&P.m);
    for (int k = 0; k < P.nsondas; k++) { free(P.amostras[k].t); free(P.amostras[k].v); }
    memset(P.amostras, 0, sizeof P.amostras);
    P.nfontes = P.nsondas = P.nondas = 0;
    P.nev = P.ev_g = P.ev_lancados = 0;
    P.t_ev = -1e9;
    memset(P.onda_hz, 0, sizeof P.onda_hz);
    P.parar = 0; P.chegou = 0; P.mudou = 0;
    P.limite = 0; P.t = 0;
    P.passo_max = passo_max; P.janela_fina = janela_fina; P.desligado = desligado;
    P.fino_ate = janela_fina; /* começa fino */
    P.mapa_ok = 0; P.i_tempo = -1;
    P.cap_amostras = cap_amostras;
    P.ativa = 1;
    pthread_mutex_unlock(&P.m);
}

/* Solta o ngspice (antes do bg_halt): deixa de esperar no fim dos passos. */
void ponte_parar(void) {
    pthread_mutex_lock(&P.m);
    P.parar = 1;
    pthread_cond_broadcast(&P.andar);
    pthread_mutex_unlock(&P.m);
}

/* Depois do bg_halt: as chamadas voltam para o Python. */
void ponte_desativar(void) {
    pthread_mutex_lock(&P.m);
    P.ativa = 0;
    P.parar = 1;
    P.chegou = 1;
    pthread_cond_broadcast(&P.andar);
    pthread_cond_broadcast(&P.chegou_c);
    pthread_mutex_unlock(&P.m);
}

static int achar_fonte(const char *nome) {
    for (int k = 0; k < P.nfontes; k++)
        if (strcasecmp(P.nome_fonte[k], nome) == 0) return k;
    return -1;
}

/* Valor de uma fonte no instante t. No próprio flanco ainda é o de antes (o passo acaba lá). */
static double valor_em(int k, double t) {
    if (P.ev_lancados && P.ev_pri[k] >= 0) {
        /* O ngspice volta atrás quando recusa um passo: o cursor anda nos dois sentidos. */
        int i = P.ev_cur[k], j;
        while (i >= 0 && P.ev[i].t >= t - 1e-12) i = P.ev[i].ant;
        for (j = i >= 0 ? P.ev[i].prox : P.ev_pri[k]; j >= 0 && P.ev[j].t < t - 1e-12; j = P.ev[j].prox) i = j;
        P.ev_cur[k] = i;
        if (i >= 0) return P.ev[i].v;
    }
    if (P.onda_hz[k] <= 0) return P.valor[k];
    double x = (t - 1e-12 - P.onda_fase[k]) * P.onda_hz[k];
    return x - floor(x) < P.onda_alto[k] ? P.valor[k] : 0.0;
}

/* O passo lançado acabou (o ngspice está parado): as mudanças dele passam a ser o valor de cada fonte. */
static void dobrar(void) {
    if (!P.ev_lancados) return;
    for (int i = 0; i < P.nev; i++) {
        int k = P.ev[i].k;
        P.valor[k] = P.ev[i].v;
        P.nondas -= P.onda_hz[k] > 0;
        P.onda_hz[k] = 0;
        P.ev_pri[k] = P.ev_cur[k] = -1;
    }
    if (P.nev > 0) P.t_ev = P.ev[P.nev - 1].t;
    P.nev = P.ev_g = P.ev_lancados = 0;
}

static int por_tempo(const void *a, const void *b) {
    const evento *x = a, *y = b;
    return x->t < y->t ? -1 : x->t > y->t ? 1 : x->ordem - y->ordem;
}

/* Muda o valor de uma fonte (cria-a se for nova), com PWM se hz > 0. Devolve 1 se mudou, -1 se já não cabe. */
int ponte_fonte(const char *nome, double valor, double hz, double alto, double fase) {
    pthread_mutex_lock(&P.m);
    dobrar();
    int k = achar_fonte(nome), mudou = 0;
    if (k < 0 && P.nfontes < MAX_FONTES && strlen(nome) < MAX_NOME) {
        k = P.nfontes++;
        strcpy(P.nome_fonte[k], nome);
        P.ptr_fonte[k] = NULL;
        P.valor[k] = P.desligado;
        P.ev_pri[k] = P.ev_cur[k] = -1;
        mudou = 1;
    }
    if (k >= 0) {
        if (P.valor[k] != valor || P.onda_hz[k] != hz || (hz > 0 && (P.onda_alto[k] != alto || P.onda_fase[k] != fase))) mudou = 1;
        P.valor[k] = valor;
        P.nondas += (hz > 0) - (P.onda_hz[k] > 0);
        P.onda_hz[k] = hz; P.onda_alto[k] = alto; P.onda_fase[k] = fase;
        if (mudou && P.fino_ate < P.limite + P.janela_fina) P.fino_ate = P.limite + P.janela_fina;
        if (mudou && P.limite > 0) { P.mudou = 1; P.t_mudou = P.limite; }
    }
    pthread_mutex_unlock(&P.m);
    return k < 0 ? -1 : mudou;
}

/* Mudanças de uma fonte dentro do próximo passo: em t[i] passa a valer v[i]. 0, ou -1 se a fonte não existe
 * ou não há memória. */
int ponte_eventos(const char *nome, const double *t, const double *v, int n) {
    pthread_mutex_lock(&P.m);
    dobrar();
    int k = achar_fonte(nome), r = k < 0 ? -1 : 0;
    if (r == 0 && P.nev + n > P.cap_ev) {
        int cap = P.cap_ev ? P.cap_ev : 1024;
        while (cap < P.nev + n) cap *= 2;
        evento *novo = realloc(P.ev, sizeof(evento) * cap);
        if (novo) { P.ev = novo; P.cap_ev = cap; }
        else r = -1;
    }
    for (int i = 0; r == 0 && i < n; i++, P.nev++)
        P.ev[P.nev] = (evento){ t[i], v[i], k, P.nev, -1, -1 };
    pthread_mutex_unlock(&P.m);
    return r;
}

int ponte_sonda(const char *no) {
    pthread_mutex_lock(&P.m);
    int k = -1;
    for (int j = 0; j < P.nsondas; j++)
        if (strcasecmp(P.nome_sonda[j], no) == 0) k = j;
    if (k < 0 && P.nsondas < MAX_SONDAS && strlen(no) < MAX_NOME) {
        k = P.nsondas++;
        strcpy(P.nome_sonda[k], no);
        P.amostras[k].cap = P.cap_amostras;
        P.amostras[k].t = malloc(sizeof(double) * P.cap_amostras);
        P.amostras[k].v = malloc(sizeof(double) * P.cap_amostras);
        P.amostras[k].ini = P.amostras[k].n = 0;
        P.tem_ultimo[k] = 0;
        P.mapa_ok = 0;
    }
    pthread_mutex_unlock(&P.m);
    return k;
}

void ponte_lancar(double t1) {
    pthread_mutex_lock(&P.m);
    dobrar();
    if (P.nev > 0) { /* por ordem de tempo, e cada mudança ligada às outras da mesma fonte */
        qsort(P.ev, P.nev, sizeof(evento), por_tempo);
        int ult[MAX_FONTES];
        for (int k = 0; k < P.nfontes; k++) ult[k] = -1;
        for (int i = 0; i < P.nev; i++) {
            int k = P.ev[i].k;
            P.ev[i].ant = ult[k]; P.ev[i].prox = -1;
            if (ult[k] >= 0) P.ev[ult[k]].prox = i;
            else P.ev_pri[k] = i;
            ult[k] = i;
        }
    }
    P.ev_lancados = P.nev > 0;
    P.chegou = 0;
    if (t1 > P.limite) P.limite = t1;
    pthread_cond_broadcast(&P.andar);
    pthread_mutex_unlock(&P.m);
}

/* Espera que o ngspice chegue ao fim do passo lançado. 1 = chegou, 0 = timeout. */
int ponte_esperar(double timeout_s) {
    struct timeval agora;
    gettimeofday(&agora, NULL);
    double fim = agora.tv_sec + agora.tv_usec * 1e-6 + timeout_s;
    struct timespec ts = { (time_t)fim, (long)((fim - floor(fim)) * 1e9) };
    pthread_mutex_lock(&P.m);
    int r = 0;
    while (!P.chegou) {
        r = pthread_cond_timedwait(&P.chegou_c, &P.m, &ts);
        if (r == ETIMEDOUT) break;
    }
    int ok = P.chegou;
    pthread_mutex_unlock(&P.m);
    return ok;
}

/* O fio de fundo do ngspice acabou: acordar quem espera. */
void ponte_fim(void) {
    pthread_mutex_lock(&P.m);
    P.chegou = 1;
    pthread_cond_broadcast(&P.chegou_c);
    pthread_mutex_unlock(&P.m);
}

double ponte_tempo(void) { return P.t; }

/* Última tensão de uma sonda; 0 se ainda não há. */
int ponte_ultimo(int k, double *v) {
    pthread_mutex_lock(&P.m);
    int ok = k >= 0 && k < P.nsondas && P.tem_ultimo[k];
    if (ok) *v = P.ultimo[k];
    pthread_mutex_unlock(&P.m);
    return ok;
}

int ponte_n_amostras(int k) {
    pthread_mutex_lock(&P.m);
    int n = (k >= 0 && k < P.nsondas) ? P.amostras[k].n : 0;
    pthread_mutex_unlock(&P.m);
    return n;
}

/* Copia até `max` amostras da sonda k (as mais antigas primeiro) e esquece-as. */
int ponte_ler(int k, double *t, double *v, int max) {
    pthread_mutex_lock(&P.m);
    int n = 0;
    if (k >= 0 && k < P.nsondas) {
        anel *a = &P.amostras[k];
        n = a->n < max ? a->n : max;
        for (int j = 0; j < n; j++) {
            int i = (a->ini + j) % a->cap;
            t[j] = a->t[i];
            v[j] = a->v[i];
        }
        a->ini = (a->ini + n) % a->cap;
        a->n -= n;
    }
    pthread_mutex_unlock(&P.m);
    return n;
}

/* --- chamadas da libngspice (no fio de fundo dela) ------------------------------------- */

int ponte_get_vsrc(double *tensao, double t, char *nome, int id, void *user) {
    if (!P.ativa) {
        if (P.py_fonte) return P.py_fonte(tensao, t, nome, id, user);
        *tensao = 0.0;
        return 0;
    }
    /* Sem cadeado: um double escrito pelo Python lê-se inteiro (como no Python com o GIL);
     * as fontes só mudam entre passos, com o ngspice parado no GetSyncData. */
    int n = P.nfontes;
    for (int k = 0; k < n; k++)
        if (P.ptr_fonte[k] == nome) { *tensao = valor_em(k, t); return 0; }
    pthread_mutex_lock(&P.m);
    int k = achar_fonte(nome ? nome : "");
    if (k >= 0) { P.ptr_fonte[k] = nome; *tensao = valor_em(k, t); }
    else *tensao = P.desligado;
    pthread_mutex_unlock(&P.m);
    return 0;
}

int ponte_get_sync(double t, double *dt, double dt_antes, int refazer, int id, int onde, void *user) {
    if (!P.ativa) return P.py_sinc ? P.py_sinc(t, dt, dt_antes, refazer, id, onde, user) : 0;
    pthread_mutex_lock(&P.m);
    if (t >= P.limite - 1e-12 && P.t < t - 1e-15 && !P.parar) {
        /* O ngspice chama isto duas vezes por ponto, e o ponto de `t` só chega (SendData)
         * entre as duas: parar na segunda, para o último ponto do passo já cá estar. */
        pthread_mutex_unlock(&P.m);
        return 0;
    }
    while (t >= P.limite - 1e-12 && !P.parar) {
        P.chegou = 1;
        pthread_cond_broadcast(&P.chegou_c);
        pthread_cond_wait(&P.andar, &P.m);
    }
    double flanco = 1e30; /* o próximo instante em que uma fonte salta */
    if (P.mudou) { /* mudaram no início deste passo: um ponto logo a seguir */
        if (t > P.t_mudou + 1e-15) P.mudou = 0;
        else flanco = P.t_mudou + DEPOIS;
    }
    if (t < P.fino_ate && *dt > P.passo_max) *dt = P.passo_max; /* perto de uma mudança: passo fino */
    if (P.nondas > 0)
        for (int k = 0; k < P.nfontes; k++) {
            if (P.onda_hz[k] <= 0) continue;
            /* PWM: um ponto em cada flanco, e passos finos logo a seguir a ele */
            double per = 1 / P.onda_hz[k], x = (t + 1e-12 - P.onda_fase[k]) / per, f = (x - floor(x)) * per, sobe = P.onda_alto[k] * per;
            double falta = (f < sobe ? sobe : per) - f, desde = f < sobe ? f : f - sobe;
            if (desde < 2e-12) *dt = fmin(*dt, PRIMEIRO);
            if (falta > 1e-12) flanco = fmin(flanco, t + falta);
        }
    if (P.ev_lancados || t - P.t_ev < P.janela_fina) {
        /* Mudanças a meio do passo: um ponto em cada uma, e passos finos logo a seguir */
        while (P.ev_g > 0 && P.ev[P.ev_g - 1].t > t + 1e-12) P.ev_g--;
        while (P.ev_g < P.nev && P.ev[P.ev_g].t <= t + 1e-12) P.ev_g++;
        double ult = P.ev_g > 0 ? P.ev[P.ev_g - 1].t : P.t_ev, prox = P.ev_g < P.nev ? P.ev[P.ev_g].t : P.limite;
        if (t - ult < P.janela_fina) *dt = fmin(*dt, P.passo_max);
        if (t - ult < 1e-12) *dt = fmin(*dt, PRIMEIRO);
        if (P.ev_g < P.nev) flanco = fmin(flanco, prox);
    }
    if (t + *dt > P.limite) { /* o último ponto do passo cai no fim dele */
        double d = P.limite - t;
        *dt = d > 1e-15 ? d : 1e-15;
    }
    /* Um ponto certo em cada salto. Com uma quebra já lá posta, o ngspice corta a meio o passo que lhe chega
     * (e outra vez a meio o seguinte, até ao passo mínimo): esse vai até ao salto. */
    double falta = flanco - t;
    int salta = flanco <= P.limite && (*dt >= falta - 1e-15 || fabs(2 * *dt - falta) < 1e-9 * falta);
    if (salta) *dt = falta;
    double te = t + *dt; /* a mesma soma que o ngspice faz */
    pthread_mutex_unlock(&P.m);
    /* A quebra põe-se só quando o passo vai mesmo começar: o integrador esquece nela a derivada de antes. */
    if (salta && P.quebra && (onde == 0 || refazer)) P.quebra(te);
    return 0;
}

int ponte_send_data(vecvaluesall *v, int n, int id, void *user) {
    if (!P.ativa) return P.py_dados ? P.py_dados(v, n, id, user) : 0;
    pthread_mutex_lock(&P.m);
    if (!P.mapa_ok) {
        P.i_tempo = -1;
        for (int k = 0; k < P.nsondas; k++) P.indice[k] = -1;
        for (int j = 0; j < v->veccount; j++) {
            const char *nome = v->vecsa[j]->name ? v->vecsa[j]->name : "";
            if (strcasecmp(nome, "time") == 0) P.i_tempo = j;
            for (int k = 0; k < P.nsondas; k++)
                if (strcasecmp(nome, P.nome_sonda[k]) == 0) P.indice[k] = j;
        }
        P.mapa_ok = 1;
    }
    if (P.i_tempo >= 0 && P.i_tempo < v->veccount) {
        double t = v->vecsa[P.i_tempo]->creal;
        P.t = t;
        for (int k = 0; k < P.nsondas; k++) {
            int j = P.indice[k];
            if (j < 0 || j >= v->veccount) continue;
            double x = v->vecsa[j]->creal;
            P.ultimo[k] = x;
            P.tem_ultimo[k] = 1;
            anel *a = &P.amostras[k];
            if (a->cap <= 0) continue;
            int i = (a->ini + a->n) % a->cap;
            a->t[i] = t;
            a->v[i] = x;
            if (a->n < a->cap) a->n++;
            else a->ini = (a->ini + 1) % a->cap; /* cheio: esquece a mais antiga (como o deque) */
        }
    }
    pthread_mutex_unlock(&P.m);
    return 0;
}
