/* Pynth DSP-Kern in C: die Schleifen pro Sample, die in numpy nicht oder nur
 * teuer gehen. Wird beim Start von pynth/fast.py einmal mit `cc` uebersetzt
 * und per ctypes geladen. Pflicht: ohne C-Kern startet pynth nicht.
 *
 * Alles double, alle Arrays zusammenhaengend (C-Order).
 */
#include <math.h>
#include <stddef.h>

#define EXP_K 6.9          /* muss zu voices.EXP_K passen */
#define REL_FLOOR 0.0010077854290485105   /* exp(-EXP_K), muss zu voices.REL_FLOOR passen */
#define TWO_PI 6.283185307179586

/* Wellenform-IDs, muessen zu fast.WAVE_ID passen */
enum { W_SINE = 0, W_SAW = 1, W_SQUARE = 2, W_TRI = 3 };

static inline double polyblep(double t, double dt)
{
    if (t < dt) {
        double x = t / dt;
        return x + x - x * x - 1.0;
    }
    if (t > 1.0 - dt) {
        double x = (t - 1.0) / dt;
        return x * x + x + x + 1.0;
    }
    return 0.0;
}

static inline double osc(int w, double t, double dt)
{
    switch (w) {
    case W_SINE:
        return sin(TWO_PI * t);
    case W_SAW:
        return 2.0 * t - 1.0 - polyblep(t, dt);
    case W_SQUARE: {
        double t2 = t + 0.5;
        if (t2 >= 1.0) t2 -= 1.0;
        return (t < 0.5 ? 1.0 : -1.0) + polyblep(t, dt) - polyblep(t2, dt);
    }
    case W_TRI:
        return 4.0 * fabs(t - 0.5) - 1.0;
    }
    return 0.0;
}

/* Parameter pro Stimme (NVP doubles):
 *  0 wave1  1 inc1  2 level1  3 wave2  4 inc2  5 level2
 *  6 released  7 t (bzw. t_rel wenn released)  8 start_level
 *  9 attack[samples]  10 decay[samples]  11 sustain  12 rel_level
 *  13 release[samples]  14 velocity
 *  15 Attack-Kurve: 0 = linear, 1 = analog (RC-Ladekurve), dazwischen gemischt
 *  16 inc1 am Blockende  17 inc2 am Blockende (Analog-Drift: Tonhoehe gleitet
 *     ueber den Block von inc zu inc_end, keine Stufen)
 * phases: 2 pro Stimme (Osc 1, Osc 2), werden fortgeschrieben.
 * pmod: Tonhoehen-Faktor pro Sample oder NULL.
 * mix/envsum werden aufaddiert (vorher nullen).
 * envmax: groesster Huellkurvenwert (ohne Velocity) ueber alle Stimmen, pro
 * Sample, fuer die Filter-Huellkurve, oder NULL. Vorher nullen.
 */
#define NVP 18

/* Analoge Attack: Kondensator laedt gegen 1,3 statt 1 (wie klassische
 * ADSR-Chips), erreicht 1 genau bei t = a. ln(1,3/0,3) */
#define ATK_RC 1.4663370687934272

void render_voices(int nv, int n, const double *vp, double *phases,
                   const double *pmod, double *mix, double *envsum, double *envmax)
{
    for (int v = 0; v < nv; v++) {
        const double *q = vp + v * NVP;
        int w1 = (int)q[0], w2 = (int)q[3];
        double inc1 = q[1], l1 = q[2], inc2 = q[4], l2 = q[5];
        int released = q[6] != 0.0;
        double t = q[7], start = q[8], a = q[9], d = q[10], s = q[11];
        double rel = q[12], r = q[13], vel = q[14];
        double curve = q[15];
        double dinc1 = (q[16] - inc1) / n, dinc2 = (q[17] - inc2) / n;
        /* RC-Attack rekursiv: qa = exp(-ATK_RC * tt / a) */
        double qa = 0.0, qmul = 1.0, anorm = 0.0;
        if (!released && curve > 0.0 && t < a) {
            qa = exp(-ATK_RC * t / a);
            qmul = exp(-ATK_RC / a);
            anorm = 1.0 / (1.0 - exp(-ATK_RC));
        }
        double ph1 = phases[2 * v], ph2 = phases[2 * v + 1];

        /* Huellkurve rekursiv statt exp() pro Sample */
        double e = 0.0, mul = 1.0, dec = 0.0, dmul = exp(-EXP_K / d);
        double rfloor = 0.0, rnorm = 1.0;
        if (released) {
            /* Release endet genau bei 0 statt bei -60 dB abzubrechen (sonst Klick
             * beim Abschalten der Stimme): Kurve um exp(-EXP_K) abgesenkt und
             * wieder auf rel gestreckt, ab t = r bleibt sie bei 0. Wie voices.level(). */
            e = rel * exp(-EXP_K * t / r);
            mul = exp(-EXP_K / r);
            rfloor = rel * REL_FLOOR;
            rnorm = 1.0 / (1.0 - REL_FLOOR);
        } else if (t >= a) {
            dec = exp(-EXP_K * (t - a) / d);
        }

        for (int i = 0; i < n; i++) {
            double env;
            if (released) {
                env = (e - rfloor) * rnorm;
                if (env < 0.0) env = 0.0;
                e *= mul;
            } else {
                double tt = t + i;
                if (tt < a) {
                    double x = tt / a;
                    if (curve > 0.0) {
                        x += curve * ((1.0 - qa) * anorm - x);
                        qa *= qmul;
                    }
                    env = start + (1.0 - start) * x;
                } else {
                    if (tt - a < 1.0) dec = exp(-EXP_K * (tt - a) / d);  /* Uebergang Attack->Decay */
                    env = s + (1.0 - s) * dec;
                    dec *= dmul;
                }
            }
            if (envmax && env > envmax[i]) envmax[i] = env;
            env *= vel;

            double pm = pmod ? pmod[i] : 1.0;
            double dt1 = inc1 * pm, dt2 = inc2 * pm;
            inc1 += dinc1;
            inc2 += dinc2;
            ph1 += dt1;
            ph1 -= floor(ph1);
            ph2 += dt2;
            ph2 -= floor(ph2);
            double o = 0.0;
            if (l1 > 0.0) o += l1 * osc(w1, ph1, dt1);
            if (l2 > 0.0) o += l2 * osc(w2, ph2, dt2);
            mix[i] += o * env;
            envsum[i] += env;
        }
        phases[2 * v] = ph1;
        phases[2 * v + 1] = ph2;
    }
}

/* Hall (Freeverb-Art, Mono): nc parallele Kammfilter mit Hoehendaempfung in
 * der Rueckkopplung (jede Runde dunkler, wie ein echter Raum), danach na
 * Allpaesse in Reihe fuer Dichte. Alle Ringpuffer liegen hintereinander in buf,
 * len[i] = Verzoegerung der Leitung i (erst die Kammfilter, dann die Allpaesse),
 * pos[i] = Leseposition (in/out), lp[i] = Zustand der Daempfung (nc Werte).
 *  g: Rueckkopplung der Kammfilter (Nachhallzeit), damp: 0 = hell, 1 = dunkel
 *  ap: Rueckkopplung der Allpaesse, gin: Eingangspegel */
void reverb(int n, const double *x, double *y, double *buf, const int *len, int *pos,
            double *lp, int nc, int na, double g, double damp, double ap, double gin)
{
    double keep = 1.0 - damp;
    for (int i = 0; i < n; i++) {
        double in = x[i] * gin, acc = 0.0;
        double *b = buf;
        for (int c = 0; c < nc; c++) {
            int p = pos[c];
            double out = b[p];
            lp[c] = out * keep + lp[c] * damp;
            b[p] = in + g * lp[c];
            acc += out;
            if (++p == len[c]) p = 0;
            pos[c] = p;
            b += len[c];
        }
        for (int k = nc; k < nc + na; k++) {
            int p = pos[k];
            double past = b[p];
            double v = acc + ap * past;
            b[p] = v;
            acc = past - ap * v;
            if (++p == len[k]) p = 0;
            pos[k] = p;
            b += len[k];
        }
        y[i] = acc;
    }
    for (int c = 0; c < nc; c++)
        if (!isfinite(lp[c])) lp[c] = 0.0;
}

/* Echo wie ein Bandecho: jede Wiederholung laeuft durch Tief- und Hochpass
 * (wird dunkler und duenner) und eine sanfte Saettigung (tanh), die
 * Verzoegerung gleitet zum Ziel (Drehen an der Zeit zieht die Tonhoehe wie
 * beim Band, statt zu knacksen). Lesen mit linearer Interpolation.
 *  buf/size: Ringpuffer, w: Schreibposition (in/out)
 *  st: [0] aktuelle Verzoegerung in Samples (0 = noch keine), [1] Tiefpass,
 *      [2] Hochpass-Zustand
 *  target: Ziel-Verzoegerung in Samples, glide: Anteil pro Sample, max_step:
 *  groesste Aenderung der Verzoegerung pro Sample (begrenzt den Tonhoehensprung)
 *  fb: Rueckkopplung, lpc/hpc: Einpol-Koeffizienten (1 - exp(-2 pi f / sr))
 *  y: das gefilterte Echo (ohne trockenes Signal) */
void tape_delay(int n, const double *x, double *y, double *buf, int size, int *w,
                double *st, double target, double glide, double max_step,
                double fb, double lpc, double hpc)
{
    int wp = *w;
    double d = st[0], l = st[1], h = st[2];
    if (target < 1.0) target = 1.0;
    if (target > size - 2) target = size - 2;
    if (d <= 0.0) d = target;
    for (int i = 0; i < n; i++) {
        double step = (target - d) * glide;
        if (step > max_step) step = max_step;
        if (step < -max_step) step = -max_step;
        d += step;
        double rp = wp - d;
        int r0 = (int)floor(rp);
        double fr = rp - r0;
        if (r0 < 0) r0 += size;
        int r1 = r0 + 1;
        if (r1 == size) r1 = 0;
        double echo = buf[r0] + fr * (buf[r1] - buf[r0]);
        l += lpc * (echo - l);
        h += hpc * (l - h);
        double e = l - h;
        y[i] = e;
        buf[wp] = x[i] + fb * tanh(e);
        if (++wp == size) wp = 0;
    }
    if (!isfinite(l) || !isfinite(h)) l = h = 0.0;
    *w = wp;
    st[0] = d; st[1] = l; st[2] = h;
}

/* 4-Pol-Ladder-Tiefpass (24 dB/Okt.) im Stil des Moog-Filters, als
 * Zero-Delay-Feedback-Struktur aus vier TPT-One-Poles (Zavalishin).
 * Saettigung: tanh() am Eingang der Kette (nach der Rueckkopplung). Dadurch
 * bleibt die Resonanz begrenzt: bei k > 4 schwingt das Filter sanft selbst,
 * statt zu explodieren.
 *  cutoff: Hz pro Sample (schon begrenzt), k: Resonanz 0..~4.2
 *  drive: Vorverstaerkung in die Saettigung, makeup: Ausgangspegel
 *  comp: Bass-Ausgleich (Ladder verliert mit Resonanz Pegel)
 *  state: 4 doubles */
void ladder_lowpass(int n, const double *x, double *y, const double *cutoff,
                    double k, double drive, double makeup, double comp,
                    double sr, double *state)
{
    double s1 = state[0], s2 = state[1], s3 = state[2], s4 = state[3];
    double pi_sr = M_PI / sr;
    for (int i = 0; i < n; i++) {
        double g = tan(cutoff[i] * pi_sr);
        double G = g / (1.0 + g);
        double inv = 1.0 / (1.0 + g);
        /* Ausgang der Kette ohne Eingang (nur Zustaende) */
        double S = (G * G * G * s1 + G * G * s2 + G * s3 + s4) * inv;
        double G4 = G * G * G * G;
        double u = (drive * comp * x[i] - k * S) / (1.0 + k * G4);
        u = tanh(u);
        double v, y1, y2, y3, y4;
        v = (u - s1) * G;  y1 = v + s1; s1 = y1 + v;
        v = (y1 - s2) * G; y2 = v + s2; s2 = y2 + v;
        v = (y2 - s3) * G; y3 = v + s3; s3 = y3 + v;
        v = (y3 - s4) * G; y4 = v + s4; s4 = y4 + v;
        y[i] = y4 * makeup;
    }
    if (!isfinite(s1) || !isfinite(s2) || !isfinite(s3) || !isfinite(s4))
        s1 = s2 = s3 = s4 = 0.0;
    state[0] = s1; state[1] = s2; state[2] = s3; state[3] = s4;
}

/* Allgemeiner IIR-Filter wie scipy.signal.lfilter (Direktform II transponiert),
 * a[0] muss 1 sein. b und a haben beide m+1 Koeffizienten, z hat m Werte (in/out).
 * Ersetzt scipy fuer Pink-Noise, LFO-Glaettung und Hall-Daempfung, damit pynth
 * scipy beim Start nicht laden muss. */
void iir_filter(int n, const double *x, double *y, const double *b, const double *a,
                int m, double *z)
{
    for (int i = 0; i < n; i++) {
        double xi = x[i];
        double yi = b[0] * xi + (m > 0 ? z[0] : 0.0);
        for (int k = 0; k < m - 1; k++)
            z[k] = b[k + 1] * xi + z[k + 1] - a[k + 1] * yi;
        if (m > 0)
            z[m - 1] = b[m] * xi - a[m] * yi;
        y[i] = yi;
    }
}
