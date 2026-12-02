#include "syssage/collectors/collector.hpp"

#include <spdlog/spdlog.h>

#include "syssage/util/json.hpp"

namespace syssage {

void emit_collector_error(CollectorContext& ctx, std::string_view collector,
                          const std::string& message) {
  spdlog::warn("collector={} error: {}", collector, message);
  Event event;
  event.ts = ctx.clock.wall_ms();
  event.topic = Topic::kServices;
  event.severity = Severity::kWarning;
  event.source = std::string(source::kCollector);
  event.type = std::string(event_type::kCollectorError);
  event.message =
      truncate_text("Collector '" + std::string(collector) + "' error: " + message, 500);
  event.fields_json = dump_json(nlohmann::json{{"collector", std::string(collector)}});
  ctx.sink.on_event(std::move(event));
}

}  // namespace syssage
