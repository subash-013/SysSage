export const sessionsKey = ['sessions'] as const;
export const messagesKey = (sessionId: string) => ['messages', sessionId] as const;
