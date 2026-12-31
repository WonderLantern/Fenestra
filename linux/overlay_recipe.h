/* Pure recipe/digest/mountinfo parsing and verified range-composition helpers
 * for the Linux file overlay tool. Contains zero mount(2)/umount2(2) syscalls
 * so every parser and verifier is directly host-testable without CAP_SYS_ADMIN. */
#ifndef FENESTRA_LINUX_OVERLAY_RECIPE_H
#define FENESTRA_LINUX_OVERLAY_RECIPE_H

#include <stddef.h>
#include <stdint.h>
#include <sys/stat.h>
#include <sys/types.h>
#include "fenestra_overlay_ranges.h"

int fx_overlay_parse_digest(const char *text, uint8_t out[32]);
int fx_overlay_parse_max_bytes(const char *text, uint64_t *out);
int fx_overlay_unescape_mountinfo(const char *src, size_t len, char *dst, size_t cap);
int fx_overlay_mountinfo_line_matches(const char *line, const char *target_canon);

ssize_t fx_overlay_read_retry(int fd, void *data, size_t bytes);
int fx_overlay_copy_verified_fd(int source, int destination, const uint8_t expected[32], uint64_t limit);
int fx_overlay_read_recipe_fd(int fd, uint8_t *data, size_t bytes, const uint8_t expected[32]);
int fx_overlay_write_fragment_fd(int fd, uint64_t offset, const uint8_t *data, uint64_t bytes);
FxResult fx_overlay_read_snapshot_cb(void *context, uint64_t offset, void *data, uint32_t bytes, uint32_t *actual);

int fx_overlay_load_recipe_checked(int source, const struct stat *source_stat, const uint8_t digest[32],
                                   const uint8_t identity[32], uint64_t limit,
                                   uint8_t **recipe_out, uint64_t *recipe_bytes_out,
                                   FxOverlayRangeRegion64 *region_out);

int fx_overlay_compose_ranges_loaded(const uint8_t *recipe, uint64_t recipe_bytes,
                                     const FxOverlayRangeRegion64 *region,
                                     int target, int stage, const struct stat *target_stat,
                                     const uint8_t identity[32], uint64_t limit);

#endif
