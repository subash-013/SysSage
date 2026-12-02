import { useLocation, useParams } from 'react-router-dom';
import { ChatWindow } from '../components/ChatWindow';

export function ChatPage() {
  const { sessionId } = useParams<{ sessionId: string }>();
  const location = useLocation();
  // Keyed by navigation so "New chat" and conversation switches reset the draft and focus.
  return <ChatWindow key={location.key} sessionId={sessionId} />;
}
