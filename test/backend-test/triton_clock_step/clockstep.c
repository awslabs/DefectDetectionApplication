/*
 * Copyright 2026 Amazon Web Services, Inc.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

/*
 * LD_PRELOAD library for the reproduction of the clock step crash of Triton's
 * Python backend (.kiro/specs/triton-python-stub-clock-step-crash).
 *
 * It shows one process what a step of the wall clock during a timed wait
 * looks like, without changing a clock of the machine.
 *
 * clockstep_arm(us): from now on gettimeofday() of this process returns a
 * time that is `us` microseconds behind the kernel's wall clock. A deadline
 * "now + limit" that is computed from such a reading and handed to
 * sem_timedwait() is too early by `us`. That is the deadline of a wait
 * during which the wall clock is set forward by `us`. A negative `us` gives
 * the deadline of a wait during which the clock is set back.
 *
 * The first sem_timedwait() that ends with ETIMEDOUT while the library is
 * armed disarms it: the step has happened, and from then on the process
 * reads the true time again, as it does after a real step.
 *
 * clockstep_arm(0) disarms. clockstep_timeouts() returns how many waits
 * ended with ETIMEDOUT while the library was armed.
 *
 * Boost's get_system_time(), from which the Python backend computes its
 * deadlines, reads gettimeofday(). Boost.Interprocess hands the deadline to
 * sem_timedwait() and to pthread_mutex_timedlock().
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <semaphore.h>
#include <stdatomic.h>
#include <sys/time.h>
#include <time.h>

static _Atomic long offset_us = 0;
static _Atomic long timeouts = 0;

void
clockstep_arm(long us)
{
    atomic_store(&offset_us, us);
}

long
clockstep_timeouts(void)
{
    return atomic_load(&timeouts);
}

int
gettimeofday(struct timeval *restrict tv, void *restrict tz)
{
    static int (*real)(struct timeval *, void *) = 0;
    if (!real) {
        real = (int (*)(struct timeval *, void *))dlsym(RTLD_NEXT, "gettimeofday");
    }
    int rc = real(tv, tz);
    long off = atomic_load(&offset_us);
    if (rc == 0 && tv && off != 0) {
        long long t = (long long)tv->tv_sec * 1000000LL + tv->tv_usec - off;
        tv->tv_sec = (time_t)(t / 1000000);
        tv->tv_usec = (suseconds_t)(t % 1000000);
    }
    return rc;
}

int
sem_timedwait(sem_t *restrict sem, const struct timespec *restrict abs_timeout)
{
    static int (*real)(sem_t *, const struct timespec *) = 0;
    if (!real) {
        real = (int (*)(sem_t *, const struct timespec *))dlsym(RTLD_NEXT, "sem_timedwait");
    }
    int rc = real(sem, abs_timeout);
    if (rc != 0 && errno == ETIMEDOUT && atomic_load(&offset_us) != 0) {
        atomic_fetch_add(&timeouts, 1);
        atomic_store(&offset_us, 0);
        errno = ETIMEDOUT;
    }
    return rc;
}
