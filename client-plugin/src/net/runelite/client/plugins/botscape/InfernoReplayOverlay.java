package net.runelite.client.plugins.botscape;

import java.awt.BasicStroke;
import java.awt.Color;
import java.awt.Dimension;
import java.awt.Font;
import java.awt.FontMetrics;
import java.awt.Graphics2D;
import java.awt.Rectangle;
import java.awt.RenderingHints;
import java.awt.geom.Path2D;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Supplier;
import net.runelite.api.Client;
import net.runelite.api.GameState;
import net.runelite.client.ui.overlay.Overlay;
import net.runelite.client.ui.overlay.OverlayLayer;
import net.runelite.client.ui.overlay.OverlayPosition;

/**
 * The Inferno replay room's timeline (user-asked 2026-12-18: "the spectate client needs a rewind UI ... kinda like we
 * have here", the hub's replay viewer): while the server plays a recorded run to this watch client (InfernoPlayback,
 * GET /inferno/playback), a bar across the bottom of the game screen: the run's hitpoints and its waves along it, where
 * it is now, drag or click to go anywhere; a wave back or on, 10 s back or on, play/pause, the speed (1x-64x), stop.
 * Only on a watch client logged in as infwatch (the host's, signed in with the server's admin key).
 */
class InfernoReplayOverlay extends Overlay
{
	private static final int[] SPEEDS = {1, 2, 4, 8, 16, 32, 64};
	private static final Color BG = new Color(20, 17, 13, 225);
	private static final Color EDGE = new Color(90, 75, 50);
	private static final Color GOLD = new Color(255, 152, 31);
	private static final Color TRACK = new Color(45, 38, 30);
	private static final Color HP = new Color(70, 190, 105);
	private static final Font FONT = new Font("SansSerif", Font.BOLD, 12);
	private static final Font SMALL = new Font("SansSerif", Font.PLAIN, 10);

	private final Client client;
	private final Supplier<String> who;
	private volatile boolean running = true;
	/** The playback's state from the last poll (null: nothing playing). */
	private volatile Map<String, Object> state;
	/** Where the buttons and the track were last drawn, for the clicks. */
	private volatile Map<String, Rectangle> buttons = Map.of();
	private volatile Rectangle track;
	/** A drag on the track: the frame under the mouse (-1: none), sent on release. */
	private volatile int dragFrame = -1;
	/** A control just sent: shown at once, until the next poll says where it is. */
	private volatile int pendingFrame = -1;
	private volatile long pendingUntil;

	final net.runelite.client.input.MouseListener mouse = new net.runelite.client.input.MouseAdapter()
	{
		@Override
		public java.awt.event.MouseEvent mousePressed(java.awt.event.MouseEvent e)
		{
			if (state == null)
			{
				return e;
			}
			Rectangle t = track;
			if (t != null && grow(t).contains(e.getPoint()))
			{
				dragFrame = frameAt(e.getX());
				e.consume();
				return e;
			}
			for (Map.Entry<String, Rectangle> b : buttons.entrySet())
			{
				if (b.getValue().contains(e.getPoint()))
				{
					e.consume();
					press(b.getKey());
					return e;
				}
			}
			return e;
		}

		@Override
		public java.awt.event.MouseEvent mouseDragged(java.awt.event.MouseEvent e)
		{
			if (dragFrame >= 0)
			{
				dragFrame = frameAt(e.getX());
				e.consume();
			}
			return e;
		}

		@Override
		public java.awt.event.MouseEvent mouseReleased(java.awt.event.MouseEvent e)
		{
			if (dragFrame >= 0)
			{
				int f = frameAt(e.getX());
				dragFrame = -1;
				show(f);
				send(Map.of("action", "seek", "frame", f));
				e.consume();
				return e;
			}
			return onUi(e);
		}

		@Override
		public java.awt.event.MouseEvent mouseClicked(java.awt.event.MouseEvent e)
		{
			return onUi(e);
		}

		private java.awt.event.MouseEvent onUi(java.awt.event.MouseEvent e)
		{
			if (state == null)
			{
				return e;
			}
			Rectangle t = track;
			if (t != null && grow(t).contains(e.getPoint()))
			{
				e.consume();
			}
			for (Rectangle b : buttons.values())
			{
				if (b.contains(e.getPoint()))
				{
					e.consume();
				}
			}
			return e;
		}
	};

	InfernoReplayOverlay(Client client, Supplier<String> who)
	{
		this.client = client;
		this.who = who;
		setPosition(OverlayPosition.DYNAMIC);
		setLayer(OverlayLayer.ABOVE_WIDGETS);
		Thread poller = new Thread(this::poll, "botscape-inferno-replay");
		poller.setDaemon(true);
		poller.start();
	}

	void stop()
	{
		running = false;
	}

	private String owner()
	{
		String n = who.get();
		return n == null ? null : n.toLowerCase();
	}

	private void poll()
	{
		while (running)
		{
			Map<String, Object> next = null;
			try
			{
				String name = owner();
				if (name != null && name.startsWith("infwatch") && client.getGameState() == GameState.LOGGED_IN)
				{
					Map<String, Object> s = Gateway.map(Gateway.get("/inferno/playback?owner=" + Gateway.enc(name)));
					next = Boolean.TRUE.equals(s.get("active")) ? s : null;
				}
			}
			catch (Exception e)
			{
				next = state;   // a missed poll keeps the bar
			}
			state = next;
			try
			{
				Thread.sleep(250);
			}
			catch (InterruptedException e)
			{
				return;
			}
		}
	}

	private void press(String button)
	{
		Map<String, Object> s = state;
		if (s == null)
		{
			return;
		}
		int frame = Gateway.num(s.get("frame"));
		switch (button)
		{
			case "play":
				send(Map.of("action", "toggle"));
				break;
			case "back":
				show(frame - 17);
				send(Map.of("action", "back", "ticks", 17));
				break;
			case "on":
				show(frame + 17);
				send(Map.of("action", "on", "ticks", 17));
				break;
			case "prev":
				send(Map.of("action", "prev-wave"));
				break;
			case "next":
				send(Map.of("action", "next-wave"));
				break;
			case "speed":
			{
				int cur = Gateway.num(s.get("speed"));
				int i = 0;
				while (i < SPEEDS.length && SPEEDS[i] <= cur)
				{
					i++;
				}
				send(Map.of("action", "speed", "speed", SPEEDS[i % SPEEDS.length]));
				break;
			}
			case "stop":
				send(Map.of("action", "stop"));
				state = null;
				break;
			default:
				break;
		}
	}

	/** A control off the client thread: the server answers with the new state. */
	private void send(Map<String, ?> body)
	{
		String name = owner();
		if (name == null)
		{
			return;
		}
		Thread t = new Thread(() ->
		{
			try
			{
				Map<String, Object> s = Gateway.map(Gateway.post("/inferno/playback/ctl?owner=" + Gateway.enc(name), body));
				if (Boolean.TRUE.equals(s.get("active")))
				{
					state = s;
				}
			}
			catch (Exception ignored)
			{
				// The next poll shows where it is.
			}
		}, "botscape-inferno-replay-ctl");
		t.setDaemon(true);
		t.start();
	}

	private void show(int frame)
	{
		pendingFrame = frame;
		pendingUntil = System.currentTimeMillis() + 800;
	}

	private int frameAt(int x)
	{
		Rectangle t = track;
		Map<String, Object> s = state;
		if (t == null || s == null)
		{
			return 0;
		}
		int frames = Math.max(1, Gateway.num(s.get("frames")));
		double f = (x - t.x) / (double) Math.max(1, t.width);
		return (int) Math.round(Math.max(0, Math.min(1, f)) * (frames - 1));
	}

	private static Rectangle grow(Rectangle r)
	{
		return new Rectangle(r.x, r.y - 6, r.width, r.height + 12);
	}

	private static String clock(int frames)
	{
		int s = (int) Math.round(frames * 0.6);
		int h = s / 3600, m = s / 60 % 60;
		return h > 0 ? String.format("%d:%02d:%02d", h, m, s % 60) : String.format("%d:%02d", m, s % 60);
	}

	@Override
	public Dimension render(Graphics2D g)
	{
		Map<String, Object> s = state;
		if (s == null)
		{
			buttons = Map.of();
			track = null;
			return null;
		}
		g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON);
		int vx = client.getViewportXOffset(), vy = client.getViewportYOffset();
		int vw = client.getViewportWidth(), vh = client.getViewportHeight();
		int w = Math.min(vw - 16, 760), h = 74;
		int x = vx + (vw - w) / 2, y = vy + vh - h - 8;
		g.setColor(BG);
		g.fillRoundRect(x, y, w, h, 10, 10);
		g.setColor(EDGE);
		g.drawRoundRect(x, y, w, h, 10, 10);

		int frames = Math.max(1, Gateway.num(s.get("frames")));
		int frame = Gateway.num(s.get("frame"));
		if (pendingFrame >= 0 && System.currentTimeMillis() < pendingUntil)
		{
			frame = Math.max(0, Math.min(frames - 1, pendingFrame));
		}
		if (dragFrame >= 0)
		{
			frame = dragFrame;
		}
		boolean playing = Boolean.TRUE.equals(s.get("playing"));

		// Row 1: the buttons, then where it is.
		Map<String, Rectangle> bs = new HashMap<>();
		int bx = x + 8, by = y + 6, bh = 22;
		String[][] row = {
			{"prev", "⏮ Wave"}, {"back", "« 10s"}, {"play", playing ? "❚❚ Pause" : "▶ Play"},
			{"on", "10s »"}, {"next", "Wave ⏭"}, {"speed", Gateway.num(s.get("speed")) + "x"}, {"stop", "■ Stop"},
		};
		g.setFont(FONT);
		FontMetrics fm = g.getFontMetrics();
		for (String[] b : row)
		{
			int bw = fm.stringWidth(b[1]) + 16;
			Rectangle r = new Rectangle(bx, by, bw, bh);
			g.setColor(b[0].equals("play") ? new Color(70, 150, 90) : new Color(60, 50, 38));
			g.fillRoundRect(r.x, r.y, r.width, r.height, 6, 6);
			g.setColor(EDGE);
			g.drawRoundRect(r.x, r.y, r.width, r.height, 6, 6);
			g.setColor(Color.WHITE);
			g.drawString(b[1], r.x + 8, r.y + 15);
			bs.put(b[0], r);
			bx += bw + 5;
		}
		buttons = bs;
		String where = "Wave " + Gateway.num(s.get("wave")) + "  ·  " + clock(frame) + " / " + clock(frames - 1)
			+ "  ·  HP " + Gateway.num(s.get("hp"));
		g.setColor(GOLD);
		g.drawString(where, Math.max(bx + 6, x + w - 8 - fm.stringWidth(where)), by + 15);

		// Row 2: the track (hitpoints along the run, the waves, where it is).
		int tx = x + 10, ty = y + 38, tw = w - 20, th = 26;
		Rectangle t = new Rectangle(tx, ty, tw, th);
		track = t;
		g.setColor(TRACK);
		g.fillRect(tx, ty, tw, th);
		List<Object> hp = Gateway.list(s.get("hpLine"));
		if (hp.size() > 1)
		{
			Path2D line = new Path2D.Double();
			for (int i = 0; i < hp.size(); i++)
			{
				double px = tx + tw * i / (double) (hp.size() - 1);
				double py = ty + th - 2 - (th - 4) * Math.min(1, Gateway.num(hp.get(i)) / 99.0);
				if (i == 0)
				{
					line.moveTo(px, py);
				}
				else
				{
					line.lineTo(px, py);
				}
			}
			g.setColor(HP);
			g.setStroke(new BasicStroke(1.5f));
			g.draw(line);
		}
		g.setFont(SMALL);
		List<Object> waves = Gateway.list(s.get("waves"));
		int lastLabel = -100;
		for (Object o : waves)
		{
			List<Object> wv = Gateway.list(o);
			if (wv.size() < 2)
			{
				continue;
			}
			int wf = Gateway.num(wv.get(1));
			int px = tx + (int) Math.round(tw * wf / (double) Math.max(1, frames - 1));
			int wave = Gateway.num(wv.get(0));
			g.setColor(wave >= 67 ? new Color(230, 80, 60, 200) : new Color(255, 200, 120, 90));
			g.drawLine(px, ty, px, ty + th);
			if (px - lastLabel > 18)
			{
				g.setColor(new Color(255, 210, 150));
				g.drawString(String.valueOf(wave), px + 2, ty + 10);
				lastLabel = px;
			}
		}
		int hx = tx + (int) Math.round(tw * frame / (double) Math.max(1, frames - 1));
		g.setColor(new Color(255, 255, 255, 40));
		g.fillRect(tx, ty, hx - tx, th);
		g.setColor(GOLD);
		g.setStroke(new BasicStroke(2f));
		g.drawLine(hx, ty - 3, hx, ty + th + 3);
		g.fillOval(hx - 5, ty - 7, 10, 10);
		g.setStroke(new BasicStroke(1f));
		return null;
	}
}
