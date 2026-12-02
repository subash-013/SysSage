#include "syssage/collectors/psi.hpp"

#include "syssage/util/fd.hpp"
#include "syssage/util/proc_parser.hpp"

namespace syssage {

void PsiCollector::collect(CollectorContext& ctx) {
  PsiSample psi;
  bool any = false;
  const auto read_resource = [&](const char* file) -> std::optional<proc::PsiValues> {
    if (!read_file_into(ctx.proc_root + "/pressure/" + file, buffer_)) return std::nullopt;
    return proc::parse_psi(buffer_);
  };

  if (const auto cpu = read_resource("cpu")) {
    psi.cpu_some = cpu->some_avg10;
    any = true;
  }
  if (const auto mem = read_resource("memory")) {
    psi.mem_some = mem->some_avg10;
    psi.mem_full = mem->full_avg10;
    any = true;
  }
  if (const auto io = read_resource("io")) {
    psi.io_some = io->some_avg10;
    psi.io_full = io->full_avg10;
    any = true;
  }

  if (!any) {
    // Kernel without PSI: values stay NULL; warn and emit a single collector_error.
    if (!unavailable_reported_) {
      emit_collector_error(ctx, name(), "PSI is unavailable (no readable /proc/pressure files)");
      unavailable_reported_ = true;
    }
    return;
  }
  unavailable_reported_ = false;
  MetricSample sample;
  sample.ts_ms = ctx.clock.wall_ms();
  sample.psi = psi;
  ctx.sink.on_sample(std::move(sample));
}

}  // namespace syssage
